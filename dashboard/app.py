"""FleetPulse dashboard (laptop):  streamlit run dashboard/app.py

Page 1  How it works  : looping animation of the whole pipeline (needs no cloud), with a plain-words explanation.
Page 2  Fleet monitor : Overview tab (one-sentence summary, fleet counts, where the data is, simulation controls)
                        and Robot details tab (tables and charts, problems first).

AWS and Snowflake are checked by a background thread (dashboard/poller.py), so the screen only reads finished answers
and never fades while waiting on the network. Status checks are free; refreshing the robot tables queries Snowflake and
is therefore on demand or on a timer you choose.

The simulator and the poller are shared across browser sessions (st.cache_resource), so reloading the page never
loses track of a simulator that is still sending data to AWS.

Note for editing: Streamlit prints the value of any bare expression, so never write `a() if x else b()` as a statement."""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402
import streamlit.components.v1 as components  # noqa: E402

from dashboard import collect, infra, status  # noqa: E402
from dashboard.poller import Poller  # noqa: E402
from dashboard.sim_runner import SINK_CHOICES, SimRunner, build_config  # noqa: E402

st.set_page_config(page_title="FleetPulse", layout="wide")


@st.cache_resource
def shared() -> dict:
    """One simulator, one poller and one Snowflake connection for the whole app (it is a single-user laptop tool)."""
    return {"runner": SimRunner(), "poller": Poller(), "sf": None, "sf_error": None, "log": [], "sf_paused": False}


SHARED = shared()
ss = st.session_state
for k in ("runner", "poller", "sf", "sf_error", "log", "sf_paused"):
    ss.setdefault(k, SHARED[k])
ss.setdefault("sim_error", None)
runner: SimRunner = ss["runner"]
poller: Poller = ss["poller"]

AUTO = {"Off": 0, "Every minute": 60, "Every 5 minutes": 300}
QUIET_AFTER_S = 30                         # same rule as MARTS.ROBOT_STATUS.is_silent

BEHAVIORS = {
    "all_publishing": "Every robot reports all the time",
    "mixed_fleet": "Mixed: some steady, some patchy, some go quiet",
    "random_on_off": "Robots switch themselves on and off at random",
}
SINK_LABELS = {
    "None (discard)": "Nowhere: just show it here (free)",
    "Local file (JSONL)": "A file on this computer (free)",
    "Firehose: JSON stream": "AWS cloud, JSON format (small AWS cost)",
    "Firehose: Parquet stream": "AWS cloud, Parquet format (small AWS cost)",
}
SINK_SHORT = {"null": "nowhere (demo only)", "jsonl": "a file on this computer", "firehose": "AWS"}
WEAR = {0.00002: "Normal", 0.0002: "Faster (overheats in about an hour of robot time)", 0.001: "Much faster (overheats in about 15 minutes of robot time)"}
ACTIVITY = {"moving": "Moving", "returning": "Going to charge", "charging": "Charging", "fault": "Stopped by a fault"}
PROBLEMS = {0: "OK", 101: "Lidar dropout", 102: "Wheel slip", 201: "Overheated", 301: "Low battery"}
CHECKS = {
    "raw_rows": "Readings received", "staging_rows": "Readings after cleaning", "raw_minus_staging_rows": "Duplicate readings removed",
    "battery_out_of_range": "Impossible battery values", "negative_motor_current": "Impossible motor readings",
    "unknown_status": "Unknown robot states", "missing_sequence_numbers": "Readings lost on the way",
}
HEADINGS = {
    "robot_id": "Robot", "status": "Doing", "problem": "Problem", "reporting": "Reporting?", "battery_pct": "Battery", "motor_temp": "Motor temp (°C)",
    "motor_current": "Motor current (A)", "silent_for_s": "Quiet for (s)", "last_seen_ts": "Last seen", "risk_pct": "Chance of overheating soon",
    "avg_temp": "Avg temp (°C)", "alert": "Flagged", "already_tripped": "Already overheated", "window_end": "As of", "run_id": "Run",
    "records": "Readings", "first_ts": "Started", "last_ts": "Last reading", "first_alert_ts": "First flagged", "notified_at": "Emailed at",
    "source": "Sent by", "check_name": "Check", "value": "Result", "ok": "Looks right?",
}
COLUMNS = {
    "Battery": st.column_config.ProgressColumn("Battery", min_value=0, max_value=100, format="%.0f%%"),
    "Chance of overheating soon": st.column_config.ProgressColumn("Chance of overheating soon", min_value=0, max_value=100, format="%.0f%%",
                                                                  help="The model's estimate that this robot overheats within about 15 minutes"),
    "Motor temp (°C)": st.column_config.NumberColumn("Motor temp (°C)", format="%.1f", help="The robot shuts down at 85 °C"),
    "Avg temp (°C)": st.column_config.NumberColumn("Avg temp (°C)", format="%.1f"),
    "Motor current (A)": st.column_config.NumberColumn("Motor current (A)", format="%.2f"),
    "Readings": st.column_config.NumberColumn("Readings", format="%d"),
    "Quiet for (s)": st.column_config.NumberColumn("Quiet for (s)", format="%.0f", help="Seconds of robot time since its last reading"),
    **{h: st.column_config.DatetimeColumn(h, format="D MMM, HH:mm:ss")
       for h in ("Last seen", "As of", "Started", "Last reading", "First flagged", "Emailed at")},
}


def note(msg: str) -> None:
    log = ([f"{time.strftime('%H:%M:%S')} {msg}"] + ss["log"])[:8]
    ss["log"] = SHARED["log"] = log


def short(exc: Exception, n: int = 300) -> str:
    return (str(exc).splitlines() or [type(exc).__name__])[0][:n]


def act(msg: str, fn) -> bool:
    """Run a control action; on failure, say so in words instead of showing a traceback."""
    try:
        fn()
        note(msg)
        return True
    except Exception as exc:
        note(f"Failed: {msg[:1].lower() + msg[1:]}")
        st.error(f"That did not work: {short(exc)}")
        return False


def default_sf_factory():
    from analytics.session import create_session

    return create_session(role="FLEETPULSE_DEV", schema="ML")


def run_label(runs: pd.DataFrame):
    by_id = runs.set_index("run_id")

    def fmt(r: str) -> str:
        row = by_id.loc[r]
        when = pd.to_datetime(row.get("first_ts"), errors="coerce")       # start time is real; later readings run on the faster simulated clock
        return f"started {when:%d %b %H:%M} · {int(row['records']):,} readings · {r}" if pd.notna(when) else f"{r} ({int(row['records']):,} readings)"
    return fmt


# ---------------------------------------------------------------- sidebar
with st.sidebar:
    st.header("Connections")
    with st.expander("AWS account", expanded=False):
        profile = st.text_input("AWS profile", os.environ.get("FLEETPULSE_AWS_PROFILE", "fleetpulse"), help="The name of your AWS credentials profile.")
        region = st.text_input("AWS region", os.environ.get("FLEETPULSE_AWS_REGION", "us-west-2"))
    aws_snap = poller.snapshot().get("aws")
    if aws_snap and not aws_snap.get("error"):
        st.success("AWS connected")
    else:
        st.info("AWS not connected. Check the profile under AWS account.")
    if ss["sf"] is None:
        if st.button("Connect to Snowflake", type="primary"):
            try:
                ss["sf"], ss["sf_error"] = default_sf_factory(), None
            except Exception as exc:
                ss["sf"], ss["sf_error"] = None, short(exc, 200)
            SHARED["sf"], SHARED["sf_error"] = ss["sf"], ss["sf_error"]
            poller.wake()
    if ss["sf"] is not None:
        st.success("Snowflake connected")
    else:
        st.info(ss["sf_error"] or "Snowflake not connected. Set the SNOWFLAKE_ variables before starting the app, then press Connect.")

    poller.configure(profile, region, (ss.get("sf_factory") or default_sf_factory) if ss["sf"] is not None else None,
                     runner, AUTO[ss.get("auto", "Off")], ss["sf_paused"])
    poller.touch()

    if ss["sf"] is not None:
        st.header("Robot data from Snowflake")
        runs_df = poller.data().get("runs")
        if runs_df is not None and len(runs_df):
            st.selectbox("Simulation run to show", runs_df.run_id.tolist(), key="run_sel", format_func=run_label(runs_df),
                         help="Newest first. Each time the simulator starts it creates a new run.")
            if ss.get("run_sel") and ss["run_sel"] != poller.data().get("run_id"):
                poller.request_run(ss["run_sel"])
            if runner.running:
                st.caption("While the simulator runs in this app, the fleet numbers come straight from it. This choice applies to the charts and the Snowflake tables.")
        if st.button("Refresh robot data now"):
            with st.spinner("Asking Snowflake..."):
                poller.refresh_data(ss.get("run_sel"))
        st.selectbox("Refresh automatically", list(AUTO), key="auto",
                     help="The status lights update by themselves for free. Refreshing the robot data uses Snowflake compute, which costs credits.")
        st.caption("Off by default, so nothing runs up a bill while you are not looking.")
        if ss["sf_paused"]:
            st.warning("You paused Snowflake from this app, so automatic refresh is held off.")
    if ss["log"]:
        st.header("Recent actions")
        for line in ss["log"]:
            st.caption(line)


# ---------------------------------------------------------------- data helpers
def sim_robots() -> list[dict] | None:
    if not runner.running:
        return None
    try:
        return runner.status()["robots"]
    except Exception:
        return None


def fleet_kpis() -> dict:
    rs = sim_robots()
    if rs is not None:
        quiet = sum(r.get("silent_for_s", 0) > QUIET_AFTER_S for r in rs)
        return {"source": "the simulator running in this app (live)", "robots": len(rs), "active": len(rs) - quiet, "silent": quiet,
                "faulted": sum(1 for r in rs if r["last"] and r["last"]["error_code"] != 0), "at_risk": None}
    d = poller.data()
    df, risk = d.get("robots"), d.get("risk")
    if df is None or df.empty:
        return {}
    silent = int(df.is_silent.fillna(False).astype(bool).sum())
    return {"source": f"Snowflake, simulation run {d['run_id']}, fetched at {time.strftime('%H:%M:%S', time.localtime(d['fetched_at']))}",
            "robots": len(df), "active": len(df) - silent, "silent": silent, "faulted": int((df.error_code.fillna(0) != 0).sum()),
            "at_risk": int(risk.alert.astype(bool).sum()) if risk is not None and len(risk) else None}


def robots_table() -> tuple[pd.DataFrame | None, str]:
    cols = ["robot_id", "problem", "reporting", "status", "battery_pct", "motor_temp", "motor_current", "silent_for_s", "last_seen_ts"]
    rs = sim_robots()
    if rs is not None:
        rows = []
        for r in rs:
            last = r["last"] or {}
            rows.append({"robot_id": r["id"], "status": last.get("status"), "silent_for_s": r.get("silent_for_s"), "error_code": last.get("error_code", 0),
                         "battery_pct": last.get("battery_pct"), "motor_temp": last.get("motor_temp"), "motor_current": last.get("motor_current"),
                         "last_seen_ts": last.get("ts"), "is_silent": r.get("silent_for_s", 0) > QUIET_AFTER_S})
        df, src = pd.DataFrame(rows), "the simulator running in this app (live)"
        cols = [c for c in cols if c != "last_seen_ts"]      # simulated clock runs ahead of real time; "Quiet for" says it plainly
    else:
        d = poller.data()
        df = d.get("robots")
        if df is None or df.empty:
            return None, ""
        df, src = df.copy(), f"Snowflake, simulation run {d['run_id']}"
    df["error_code"] = df.error_code.fillna(0).astype(int)
    df["is_silent"] = df.is_silent.fillna(False).astype(bool)
    df["problem"] = df.error_code.map(PROBLEMS).fillna("Other problem")
    df["reporting"] = df.is_silent.map({True: "Gone quiet", False: "Yes"})
    df["status"] = df.status.map(lambda v: ACTIVITY.get(v, v))
    df = df.sort_values(["error_code", "is_silent", "motor_temp"], ascending=False)
    return df[cols], src


def risk_table(risk: pd.DataFrame | None) -> pd.DataFrame | None:
    if risk is None or risk.empty:
        return risk
    df = risk.copy()
    df.insert(1, "risk_pct", (df.pop("risk_15m").astype(float) * 100).round(0))
    # Robots that already overheated score 100% but need no warning: list the ones still worth acting on first.
    return df.sort_values(["already_tripped", "risk_pct"], ascending=[True, False], key=lambda c: c.astype(bool) if c.name == "already_tripped" else c)


def checks_table(dq: pd.DataFrame | None) -> pd.DataFrame | None:
    if dq is None or dq.empty:
        return dq
    df = dq.copy()
    df["ok"] = [("Yes" if v == 0 else "No") if sev == "error" else "For information" for v, sev in zip(df.value, df.severity)]
    df["check_name"] = df.check_name.map(lambda c: CHECKS.get(c, c))
    return df[["check_name", "value", "ok"]]


def show_df(df: pd.DataFrame) -> None:
    out = df.rename(columns=HEADINGS)
    st.dataframe(out, hide_index=True, column_config={k: v for k, v in COLUMNS.items() if k in out.columns})


def top5(title: str, df: pd.DataFrame | None, caption: str = "", n: int = 5, empty: str = "Nothing to show yet.") -> None:
    st.markdown(f"**{title}**")
    if caption:
        st.caption(caption)
    if df is None or df.empty:
        st.caption(empty)
        return
    show_df(df.head(n))
    if len(df) > n:
        with st.expander(f"Show all {len(df):,} rows"):
            show_df(df)


def chart_or_note(df: pd.DataFrame | None, kind: str = "line", **kw) -> None:
    if df is None or len(df) == 0:
        st.caption("Appears once Snowflake data is loaded: connect in the sidebar and press Refresh robot data now.")
    elif kind == "bar":
        st.bar_chart(df, **kw)
    else:
        st.line_chart(df, **kw)


def find(items: list, name: str):
    return next((i for i in items if i.name == name), None)


def headline(k: dict, items: list) -> tuple[str, str]:
    """One plain sentence that answers: is everything OK?"""
    bad = [i for i in items if i.level == status.BAD]
    if bad:
        return "error", f"Something needs fixing: {bad[0].name}. {bad[0].detail[:1].upper() + bad[0].detail[1:]}."
    if not k:
        return "info", "Nothing to show yet. Start a simulation under **Run a simulation** below, or connect to Snowflake in the sidebar to look at a past run."
    parts = []
    if k["faulted"]:
        parts.append(f"{k['faulted']} reported a fault")
    if k["at_risk"]:
        parts.append(f"{k['at_risk']} may overheat within about 15 minutes")
    if k["silent"]:
        parts.append(f"{k['silent']} stopped sending data")
    if parts:
        return "warning", f"Out of {k['robots']} robots, " + ", ".join(parts) + ". See **Robot details** for which ones."
    return "success", f"All {k['robots']} robots are reporting and none has a problem."


# ---------------------------------------------------------------- page 1
def page_demo() -> None:
    st.title("How FleetPulse works")
    what, why = st.columns(2)
    with what.container(border=True, height="stretch"):
        st.subheader("What this is")
        st.markdown("FleetPulse watches a fleet of warehouse robots and warns someone by email **before** a robot overheats. "
                    "The robots are simulated, but everything they send goes through real cloud services.")
    with why.container(border=True, height="stretch"):
        st.subheader("Why this is")
        st.markdown("I'm a robotics engineer moving towards data science. Those roles expect real experience with cloud data "
                    "services, so I built this to learn them by doing: putting real AWS and Snowflake services to work on the "
                    "kind of data I already know well, telemetry from a robot fleet.")
    steps = [("1. Robots report", "Every robot sends a reading every second: battery, motor temperature, speed, and any fault."),
             ("2. AWS collects", "Amazon Web Services gathers the readings into files and stores them safely."),
             ("3. Snowflake analyses", "A data warehouse cleans the readings, spots robots that went quiet, and scores each robot's chance of overheating."),
             ("4. Email warns", "Every few minutes, robots that newly look at risk are emailed about, once each.")]
    for col, (title, text) in zip(st.columns(4), steps):
        with col.container(border=True):
            st.markdown(f"**{title}**")
            st.caption(text)
    st.subheader("Watch a reading travel")
    st.caption("A looping animation. It is not to scale and needs no cloud resources. JSON and Parquet are two file formats; you can show either path or both.")
    flow = ROOT / "dashboard" / "flow_demo.html"
    if hasattr(st, "iframe"):                    # newer Streamlit; components.v1.html is being removed
        st.iframe(flow, height=720)
    else:
        components.html(flow.read_text(), height=720, scrolling=False)
    with st.expander("Words used in this app"):
        st.markdown(
            "- **Reading**: one message from one robot (about one per second).\n"
            "- **Gone quiet**: a robot that has sent nothing for more than 30 seconds. It may have lost power or connection.\n"
            "- **Fault**: the robot itself reported a problem, such as overheating, a wheel slipping or a low battery.\n"
            "- **At risk**: the prediction model expects the robot to overheat within about 15 minutes.\n"
            "- **Simulation run**: one session of the simulator. Each start creates a new run with its own ID.\n"
            "- **AWS (Amazon Web Services)**: the cloud service that receives and stores the readings.\n"
            "- **Snowflake**: the data warehouse that analyses the readings. It charges for compute time, so heavy queries only run when you ask.\n"
            "- **Credits**: how Snowflake bills compute time.")


# ---------------------------------------------------------------- page 2 / overview (auto-updating)
STAGES = [("Robots", "Robots are producing data"), ("AWS cloud", "Data is reaching AWS"),
          ("Snowflake", "Snowflake is processing data"), ("Email alerts", "Alert timer (EventBridge)")]


def stage_card(title: str, item) -> None:
    with st.container(border=True):
        if item is None:
            st.markdown(f":gray[●] **{title}**")
            st.caption("Unknown: not connected to AWS")
            return
        word, _, rest = item.detail.partition(":")
        if item.name.startswith("Alert timer"):
            word, rest = {"ok": ("On", "at-risk robots are checked every few minutes"),
                          "idle": ("Off", "alerts are only sent when you press Run alert check now")}.get(item.level, (word, rest))
            if "not set up" in item.detail:
                word, rest = "Not set up", "the alert schedule is not deployed"
        st.markdown(f":{status.COLOR[item.level]}[●] **{title}: {word.strip()}**")
        st.caption(rest.strip()[:1].upper() + rest.strip()[1:] if rest.strip() else "")


def live_robot_line(items: list) -> list:
    """The simulator is in this process, so its line is rebuilt from it now rather than taken from the last
    background check (up to 15 s old). Otherwise the card could say 'No' right after Start while the counts say 20."""
    snap = poller.snapshot()
    if bool((snap.get("sim") or {}).get("running")) == runner.running:
        return items
    poller.wake()                                    # also refresh everything else soon
    try:
        sim = collect.snapshot(runner.status() if runner.running else None, None, None)["sim"]
    except Exception:
        return items
    fresh = find(status.evaluate({**snap, "ts": time.time(), "sim": sim}), "Robots are producing data")
    return [fresh if i.name == "Robots are producing data" and fresh else i for i in items]


@st.fragment(run_every=5)
def overview_live() -> None:
    poller.touch()                                   # someone is looking: keep the background checks going
    result = poller.latest()
    if result is None:
        with st.spinner("Checking AWS and Snowflake for the first time..."):
            result = poller.poll_once()
    items = live_robot_line(result["items"])
    k = fleet_kpis()

    kind, text = headline(k, items)
    getattr(st, kind)(text)

    st.subheader("Fleet")
    if k:
        m = st.columns(5)
        m[0].metric("Robots", k["robots"])
        m[1].metric("Reporting", k["active"], help="Sent data within the last 30 seconds")
        m[2].metric("Gone quiet", k["silent"], help="Sent nothing for more than 30 seconds: may have lost power or connection")
        m[3].metric("Faulted", k["faulted"], help="The latest reading reported a problem, such as overheating, wheel slip or low battery")
        m[4].metric("At risk", "n/a" if k["at_risk"] is None else k["at_risk"],
                    help="The model expects these to overheat within about 15 minutes. Comes from Snowflake, so it is n/a for the simulator's live numbers.")
        st.caption(f"Source: {k['source']}.")
    else:
        st.caption("No robot numbers yet.")

    st.subheader("Where the data is right now")
    cols = st.columns(4)
    for col, (title, name) in zip(cols, STAGES):
        with col:
            stage_card(title, find(items, name))
    st.caption(f"Data moves left to right. Checked {int(time.time() - result['at'])} seconds ago; this updates by itself.")

    fh = result["firehose"]
    if len(fh):
        st.subheader("Readings arriving at AWS, per minute (last hour)")
        st.line_chart(fh)

    with st.expander("Technical details: every AWS and Snowflake part"):
        st.caption(status.LEGEND + "   Every line also says it in words.")
        for group in (status.FLOW, status.AWS, status.SNOW):
            st.markdown(f"**{group}**")
            for it in (i for i in items if i.group == group):
                st.markdown(it.markdown())


# ---------------------------------------------------------------- page 2 / robot details (auto-updating)
@st.fragment(run_every=5)
def details_live() -> None:
    poller.touch()
    d = poller.data()
    if d.get("error"):
        st.warning(f"Snowflake could not be queried: {d['error']}")
    robots, src = robots_table()
    if robots is None:
        st.info("No robot data yet. Start a simulation on the Overview tab, or connect to Snowflake in the sidebar and press Refresh robot data now.")
        return
    fleet, risk = d.get("fleet"), risk_table(d.get("risk"))

    top5("Robots", robots, f"Robots with problems are listed first. Source: {src}.")
    top5("Which robots might overheat soon", risk,
         "Highest chance first, from Snowflake. 'Flagged' means it crossed the alert line and an email goes out (once per robot).",
         empty="Needs Snowflake data, with a trained model. Connect in the sidebar and press Refresh robot data now.")

    st.subheader("Over time")
    if src.startswith("the simulator") and fleet is not None and len(fleet):
        st.caption(f"These charts come from Snowflake, simulation run {d.get('run_id')}, not from the live simulator.")
    a, b = st.columns(2)
    with a:
        st.markdown("**Robots sending data, per minute**")
        chart_or_note(fleet.set_index("minute_ts")[["reporting_robots"]].rename(columns={"reporting_robots": "Robots reporting"})
                      if fleet is not None and len(fleet) else None)
    with b:
        st.markdown("**Motor temperature (°C): fleet average and hottest robot**")
        st.caption("A robot shuts down at 85 °C.")
        chart_or_note(fleet.set_index("minute_ts")[["avg_motor_temp", "max_motor_temp"]].rename(
            columns={"avg_motor_temp": "Average", "max_motor_temp": "Hottest"}) if fleet is not None and len(fleet) else None)

    top5("Emails sent", d.get("alerts"), "One row per robot that someone was emailed about.",
         empty="No emails sent yet (or snowflake/15_dashboard_grants.sql has not been run).")

    st.subheader("Behind the scenes")
    top5("Robots that stopped sending data", d.get("silent"), "From Snowflake: robots silent for more than 30 seconds of robot time, longest first.")
    top5("Simulation runs", d.get("runs"), "Newest first.")
    top5("Data checks", checks_table(d.get("dq")), "Every check marked 'Looks right?' should say Yes. A No means data was lost or malformed.")


# ---------------------------------------------------------------- simulation controls
def simulation_controls() -> None:
    if runner.error and not runner.running and not ss["sim_error"]:
        st.error(f"The simulator stopped unexpectedly: {runner.error[:300]}")
    if ss["sim_error"]:
        st.error(f"The simulator could not start: {ss['sim_error']}")

    with st.expander("Run a simulation" if not runner.running else "Simulation running: change or stop it", expanded=not runner.running):
        scenarios = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "configs").rglob("*.yaml"))
        if not runner.running:
            c1, c2, c3 = st.columns(3)
            base = c1.selectbox("Starting scenario", scenarios, format_func=scenario_label,
                                index=scenarios.index("configs/default.yaml") if "configs/default.yaml" in scenarios else 0,
                                help="Sets which robots wear out and how. The number of robots and the behaviour below override it.")
            behavior = c1.selectbox("How the robots behave", list(BEHAVIORS), format_func=BEHAVIORS.get, index=1)
            robots = c2.slider("Number of robots", 1, 60, 20)
            speed = c2.select_slider("Speed", [1, 5, 10, 30, 60, 100], value=10, format_func=lambda v: f"{v}× real time",
                                     help="At 60×, one real minute covers an hour of robot activity, so wear and overheating show up sooner.")
            sink = c3.selectbox("Send the readings to", list(SINK_CHOICES), format_func=SINK_LABELS.get,
                                help="Choose AWS to see data flow through the whole pipeline. The free options keep everything on this computer.")
            params, ok = {}, True
            if behavior == "mixed_fleet":
                st.caption("Mixed fleet: what share of robots (%) report steadily, report patchily, or suddenly go quiet and stay quiet.")
                p1, p2, p3, p4 = st.columns(4)
                params = {"continuous_pct": p1.number_input("Steady %", 0, 100, 60),
                          "random_pct": p2.number_input("Patchy %", 0, 100, 30),
                          "abrupt_pct": p3.number_input("Go quiet %", 0, 100, 10)}
                total = sum(params.values())
                if total != 100:
                    ok = False
                    p4.warning(f"These must add up to 100 (now {total}).")
            if st.button("Start simulator", type="primary", disabled=not ok):
                try:
                    runner.start(build_config(str(ROOT / base), behavior, robots, float(speed), sink, region, profile, params))
                    ss["sim_error"] = None
                    poller.wake()                             # re-check now so the status cards agree with the counts
                    note(f"Simulator started: {robots} robots, sending to {SINK_SHORT[SINK_CHOICES[sink][0]]}")
                except Exception as exc:
                    ss["sim_error"] = short(exc)            # kept across the rerun so the message stays on screen
                    note("Simulator failed to start")
                st.rerun()
            return

        try:
            s = runner.status()
        except Exception:
            s = {}
        if s:
            st.markdown(f"**{s['fleet_size']} robots** · {BEHAVIORS.get(s['behavior']['name'], s['behavior']['name'])} · "
                        f"{s['time_scale']:g}× real time · sending to {SINK_SHORT.get(s.get('sink_type'), s.get('sink_type'))} · "
                        f"{s['total_published']:,} readings so far · run `{s['run_id']}`")
        if st.button("Stop simulator"):
            with st.spinner("Stopping and sending the last readings..."):
                runner.stop()
            note("Simulator stopped")
            poller.wake()
            st.rerun()

        st.markdown("**Change it while it runs**")
        k1, k2, k3 = st.columns(3)
        with k1:
            current = s.get("behavior", {}).get("name", "mixed_fleet")
            nb = st.selectbox("How the robots behave", list(BEHAVIORS), format_func=BEHAVIORS.get, key="nb",
                              index=list(BEHAVIORS).index(current) if current in BEHAVIORS else 0)
            if st.button("Apply behaviour"):
                act(f"Behaviour changed to: {BEHAVIORS[nb]}", lambda: runner.call("set_behavior", nb))
        with k2:
            n = st.number_input("Number of robots", 0, 200, int(s.get("fleet_size", 20)), key="n_robots")
            if st.button("Change number of robots"):
                act(f"Fleet size set to {int(n)}", lambda: runner.call("scale_fleet", int(n)))
        with k3:
            ids = [r["id"] for r in s.get("robots", [])]
            if ids:
                rid = st.selectbox("Robot", ids)
                wear = st.select_slider("How fast its motor wears out", list(WEAR), value=0.00002, format_func=WEAR.get)
                if st.button("Set wear speed"):
                    act(f"{rid}: wear speed set to {WEAR[wear].split(' (')[0].lower()}", lambda: runner.call("update_params", rid, wear_rate=float(wear)))
                if st.button("Wake up this robot", help="Makes a robot that went quiet start reporting again. It does not repair motor wear."):
                    act(f"{rid} woken up", lambda: runner.call("reset_robot", rid))


def scenario_label(path: str) -> str:
    stem = Path(path).stem
    if stem == "default":
        return "Standard: one robot wears out fast"
    if stem == "predictive":
        return "Wear test: four robots wear out at different speeds"
    if stem.startswith("scenario_"):
        return f"Training scenario {stem.split('_')[-1]}: a few robots wear out and overheat"
    return stem.replace("_", " ").capitalize()


# ---------------------------------------------------------------- cloud switches and teardown
def cloud_controls() -> None:
    with st.expander("Cloud switches (advanced)"):
        c = poller.aws()
        snap = poller.snapshot().get("aws")
        if c is None or not snap or snap.get("error"):
            st.info("Connect to AWS first (sidebar), then these switches appear.")
            return
        e1, e2, e3, e4 = st.columns(4)
        inst = snap.get("ec2")
        with e1:
            st.markdown("**Cloud simulator computer**")
            st.caption("A small AWS machine that can run the simulator instead of this laptop. Costs money while it runs.")
            if inst is None:
                st.caption("Not set up.")
            elif inst["state"] in ("stopped", "stopping"):
                if st.button("Start it"):
                    act("Cloud simulator computer: start requested", lambda: infra.ec2_set(c.ec2, inst["id"], True))
            elif st.button("Stop it"):
                act("Cloud simulator computer: stop requested", lambda: infra.ec2_set(c.ec2, inst["id"], False))
        with e2:
            st.markdown("**Automatic alerts**")
            st.caption("When on, at-risk robots are checked every few minutes and emailed about.")
            rule = snap.get("rule")
            if rule == "ENABLED":
                if st.button("Turn automatic alerts off"):
                    act("Automatic alerts turned off", lambda: infra.set_rule(c.events, False))
            elif rule == "DISABLED":
                if st.button("Turn automatic alerts on"):
                    act("Automatic alerts turned on", lambda: infra.set_rule(c.events, True))
            else:
                st.caption("Not set up.")
        with e3:
            st.markdown("**Snowflake processing**")
            st.caption("Pausing stops Snowflake from preparing new data, which stops it from using credits.")
            if ss["sf"] is None:
                st.caption("Connect to Snowflake first.")
            elif not ss["sf_paused"]:
                if st.button("Pause Snowflake"):
                    res = infra.run_statements(ss["sf"], infra.SNOWFLAKE_PAUSE)
                    ss["sf_paused"] = SHARED["sf_paused"] = True
                    note(f"Pause: {sum(r['ok'] for r in res)} of {len(res)} steps succeeded")
            elif st.button("Resume Snowflake"):
                res = infra.run_statements(ss["sf"], infra.SNOWFLAKE_RESUME)
                ss["sf_paused"] = SHARED["sf_paused"] = False
                note(f"Resume: {sum(r['ok'] for r in res)} of {len(res)} steps succeeded")
        with e4:
            st.markdown("**Check for at-risk robots now**")
            st.caption("Runs the alert check once and emails about any robot newly at risk.")
            if st.button("Run alert check now"):
                try:
                    out = infra.invoke_alert_lambda(c.lam)
                    n = int(out.get("new_alerts") or 0)
                    if n:
                        st.success(f"{n} robot(s) newly at risk: {', '.join(out.get('robots', []))}. An email was sent.")
                    else:
                        st.info("No robot is newly at risk, so no email was sent.")
                    note(f"Alert check: {n} new")
                except Exception as exc:
                    st.error(f"The alert check failed: {short(exc)}")

    with st.expander("Delete the AWS setup (cannot be undone)"):
        c = poller.aws()
        if c is None:
            st.info("Connect to AWS first.")
            return
        st.warning("This empties the storage bucket and then deletes the AWS parts of FleetPulse with Terraform. "
                   "Snowflake is not touched by this button; run the SQL below yourself if you want it removed too.")
        if runner.running:
            st.caption("Tip: stop the simulator first, or it will keep trying to send readings.")
        if st.button("Show what would be deleted"):
            with st.spinner("Asking Terraform..."):
                try:
                    st.code(infra.terraform_plan_destroy()[-4000:])
                except Exception as exc:
                    st.error(f"Terraform could not run: {short(exc)}")
        phrase = st.text_input(f'Type "{infra.DESTROY_PHRASE}" to unlock the delete button')
        if st.button("Delete the AWS parts", disabled=phrase.strip() != infra.DESTROY_PHRASE):
            try:
                with st.spinner("Deleting..."):
                    out = infra.terraform_destroy(phrase, s3=c.s3, bucket=infra.bucket_name(c))
                st.success("Deleted")
                st.code(out)
                note("AWS parts deleted")
            except Exception as exc:
                st.error(str(exc)[:1500])
        st.code(infra.SNOWFLAKE_TEARDOWN_SQL, language="sql")


def page_live() -> None:
    st.title("Fleet monitor")
    tab_overview, tab_details = st.tabs(["Overview", "Robot details"])
    with tab_overview:
        overview_live()
        st.subheader("Controls")
        simulation_controls()
        cloud_controls()
    with tab_details:
        details_live()


start_live = os.environ.get("FLEETPULSE_START_PAGE") == "live"      # lets tests (and you) open straight on the Live page
pg = st.navigation([st.Page(page_demo, title="How it works", url_path="demo", default=not start_live),
                    st.Page(page_live, title="Fleet monitor", url_path="live", default=start_live)])
pg.run()
