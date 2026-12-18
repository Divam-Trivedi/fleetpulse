# Dashboard

A Streamlit app that runs on your laptop and talks to AWS and Snowflake with your own credentials.

```bash
pip install -r dashboard/requirements.txt
# once, in Snowflake as ACCOUNTADMIN: snowflake/15_dashboard_grants.sql
export SNOWFLAKE_ACCOUNT=... SNOWFLAKE_USER=... SNOWFLAKE_PASSWORD=...
streamlit run dashboard/app.py
```
The project's `.streamlit/config.toml` makes Streamlit listen on localhost only (its default is every network interface), so run it from the repository root. Optional: `FLEETPULSE_AWS_PROFILE` (default `fleetpulse`), `FLEETPULSE_AWS_REGION` (default `us-west-2`), and `FLEETPULSE_START_PAGE=live` to open on the Fleet monitor page. The app starts fine with no cloud resources; statuses show "not connected" instead of failing.

## Page 1: How it works
Four plain-words steps (robots report, AWS collects, Snowflake analyses, email warns), then a looping, not-to-scale animation: simulator, batch publisher, Firehose (JSON and Parquet conversion), S3, S3 events to SQS, Snowpipe, RAW, dynamic tables, features, model scores, then EventBridge, Lambda, SNS and the inbox. Switch between the JSON, Parquet and both-paths views and change the speed. A "Words used in this app" glossary sits underneath. It needs no cloud.

## Page 2: Fleet monitor
**Overview tab**, top to bottom:
1. **One-sentence summary** that answers "is everything OK?": green when all robots report with no problem, orange naming how many faulted, may overheat or went quiet, red when part of the pipeline is broken, blue with what to do first when there is nothing to show.
2. **Fleet:** Robots, Reporting, Gone quiet (nothing for more than 30 seconds of robot time, the same rule as `MARTS.ROBOT_STATUS`), Faulted, At risk (the model expects an overheating within about 15 minutes; Snowflake only).
3. **Where the data is right now:** four cards, left to right: Robots, AWS cloud, Snowflake, Email alerts, each with a coloured dot, a one-word answer and one short sentence.
4. **Readings arriving at AWS** per minute for the last hour.
5. **Technical details** (collapsed): one line per AWS and Snowflake part.
6. **Controls:** *Run a simulation* (scenario, behaviour, robot count, speed and destination in plain words; while running: change behaviour, fleet size, make one robot wear out faster, wake a quiet robot, stop), *Cloud switches (advanced)* (cloud simulator computer, automatic alerts, pause/resume Snowflake, run the alert check once; each switch only offers the action that makes sense for the current state) and *Delete the AWS setup*.

**Robot details tab:** robots (problems first, battery as a bar), which robots might overheat soon (as a percentage), charts over time, emails sent, then "Behind the scenes": robots that stopped sending, simulation runs and data checks (each with a plain name and a "Looks right?" column). Each table shows the first 5 rows with a "Show all N rows" expander.

### Status colors
Green: working. Orange: needs attention. Red: problem. Grey: idle or not connected. Every line also says it in words (Yes, No, Unknown, Problem, Paused), so colour is never the only signal. "Idle" is deliberately not green: the page never reports healthy for something that is not running.

### Where the numbers come from
When the simulator is running inside the dashboard, the Fleet counts and the Robots table come from it directly and update live. Otherwise they come from Snowflake for the selected simulation run.

## How it stays smooth and cheap
- **No fading or blur:** AWS and Snowflake are checked by a background thread (`dashboard/poller.py`), with the AWS calls made in parallel (about 2 seconds per check). The screen only reads the latest finished answer, which is instant. The thread stops by itself when no browser tab has been open for 90 seconds; the auto-updating parts of the page keep it alive while someone is watching.
- **Free status checks:** status lines use metadata calls only (`SHOW` commands, the Snowpipe status function, CloudWatch, describe calls), which do not wake the Snowflake warehouse.
- **Robot tables cost credits:** counts, tables and charts run real Snowflake queries, so they refresh when you press "Refresh robot data now" or on the timer you pick in the sidebar (Off by default). Auto-refresh keeps the warehouse awake, roughly 1 credit per hour on an XS warehouse. If you press Pause Snowflake under Cloud switches, auto-refresh is held off.

## Editing note
Streamlit prints the value of any bare expression. Never write `st.a() if x else st.b()` as a statement; use `if / else`. A test (`test_app_has_no_bare_expressions...`) fails if one slips in.

## Safety design
- Runs on localhost only (`.streamlit/config.toml` sets `server.address`), with your AWS profile; do not expose it on a network.
- The simulator, the background checker and the Snowflake connection are shared by every browser tab (`st.cache_resource`), so reloading the page never loses track of a simulator that is still sending to AWS.
- Teardown empties the bucket and runs `terraform destroy` only after you type the exact phrase, and can show `terraform plan -destroy` first. The Snowflake drop statements are shown for you to run yourself; the dashboard never drops Snowflake objects.
- Setup is not automated: it includes the Snowflake to AWS handshake (see `runbook.md`).

## Testing status
Status logic, collectors (including a check that they issue only metadata queries), the simulator runner, AWS helpers and teardown gating are unit tested with fakes. The app is exercised headless on both pages: with no cloud, with the simulator started from the UI, and with a fake Snowflake session. It has not been run against real AWS or Snowflake from the build environment.
