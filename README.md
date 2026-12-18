# FleetPulse

![CI](https://github.com/Divam-Trivedi/fleetpulse/actions/workflows/ci.yml/badge.svg) ![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12-3776AB?logo=python&logoColor=white) ![AWS](https://img.shields.io/badge/AWS-Firehose%20%C2%B7%20S3%20%C2%B7%20Lambda-FF9900?logo=amazonwebservices&logoColor=white) ![Snowflake](https://img.shields.io/badge/Snowflake-Snowpipe%20%C2%B7%20Snowpark-29B5E8?logo=snowflake&logoColor=white) ![Terraform](https://img.shields.io/badge/Terraform-IaC-844FBA?logo=terraform&logoColor=white)

**Warns by email before a warehouse robot overheats.** A simulated robot fleet streams telemetry through real AWS and Snowflake services, where a model scores each robot's risk in plain SQL.

![A reading travels from the robots through AWS and Snowflake to an email alert](docs/images/pipeline.gif)

<sub>One reading's journey: robots → AWS Firehose → S3 → Snowpipe → Snowflake → risk model → Lambda → email. Animation from the project's dashboard; not to scale.</sub>

## At a glance

- **Early warning:** alerts **13 to 27 minutes before** a robot overheats. In a live end-to-end re-test, 10 of 10 failing robots were caught with no false alarms; in the offline evaluation, 27 of 27.
- **Nothing lost, and it proves it:** the JSON path delivered 186,365 of 186,365 readings. When a Parquet run lost 4%, the pipeline's own data checks caught it; the cause (an IAM race in Terraform) was found and fixed.
- **Real cloud, defined as code:** 33 AWS resources in Terraform, Snowflake dynamic tables, and a model that runs as a SQL view.
- **Cost-aware:** the full live test used 0.31 Snowflake credits, and one command tears everything down.
- **Try it in a minute, no cloud needed:** `streamlit run dashboard/app.py` (see [Dashboard](#dashboard)).

**Stack:** Python (asyncio, pandas, boto3) · AWS (Kinesis Firehose, S3, SQS, Lambda, EventBridge, SNS, Secrets Manager, Glue, EC2, IAM) · Snowflake (Snowpipe, dynamic tables, Snowpark) · Terraform · Streamlit · pytest · GitHub Actions

## Dashboard

![The FleetPulse dashboard with data flowing through every stage](docs/images/dashboard.png)

A local Streamlit app that answers "is everything OK?" in one sentence, shows where the data is right now, and lets you start and steer the simulated fleet.

```bash
pip install -r dashboard/requirements.txt
streamlit run dashboard/app.py      # from the repository root; opens on localhost only
```

It works with no cloud at all: open **Fleet monitor**, choose *Nowhere (free)* as the destination and press **Start simulator**. AWS and Snowflake fill in once their credentials are available. See `docs/DASHBOARD.md`.

## Why I built this

I'm a robotics engineer moving towards data science. Those roles expect real experience with cloud data services, so I built this to learn them by doing: putting real AWS and Snowflake services to work on the kind of data I already know well, telemetry from a robot fleet. A configurable simulator stands in for the hardware; everything downstream is real infrastructure.

## Architecture

```mermaid
flowchart LR
  subgraph PROD["Producers"]
    LAP["Laptop<br/>(development)"]
    EC2["EC2 t4g.small<br/>instance role, self-stopping"]
  end
  subgraph AWS["AWS (Terraform)"]
    FHJ["Firehose (JSON)<br/>GZIP NDJSON"]
    FHP["Firehose (Parquet)<br/>Glue schema, Snappy"]
    S3[("S3<br/>raw/ and raw_parquet/")]
    EB["EventBridge<br/>schedule"]
    LAM["Lambda<br/>Snowflake connector"]
    SEC["Secrets Manager<br/>service key pair"]
    SNS["SNS<br/>email"]
  end
  subgraph SF["Snowflake"]
    PIPE["Snowpipe x2<br/>JSON and Parquet"]
    RAW[("RAW.TELEMETRY_RAW<br/>VARIANT")]
    STG["STAGING.STG_TELEMETRY<br/>typed, deduplicated"]
    MARTS["MARTS<br/>ROBOT_STATUS, FLEET_MINUTELY, DQ_SUMMARY"]
    FEAT["ML.FEATURES_1MIN<br/>per-robot baselines"]
    REG[("ML.MODEL_REGISTRY")]
    SCORE["ML.RISK_SCORES<br/>SQL view"]
    LOG[("ML.ALERT_LOG")]
    PIPE --> RAW --> STG --> MARTS
    STG --> FEAT --> SCORE
    REG --> SCORE
  end
  LAP --> FHJ
  LAP --> FHP
  EC2 --> FHJ
  EC2 --> FHP
  FHJ --> S3
  FHP --> S3
  S3 -- "S3 event to SQS" --> PIPE
  EB --> LAM
  SEC --> LAM
  LAM -- "new alerts?" --> SCORE
  LAM -- "dedupe" --> LOG
  LAM --> SNS
  TRAIN["Snowpark training job"] -- reads --> FEAT
  TRAIN -- writes --> REG
```


| Layer         | What it does                                                                                                                                                                                                                                                                                                   |
| --------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Python**    | Simulates robots (battery, motor current and temperature, wear, faults). Three fleet behaviors: all publishing; a percentage split of continuous / random / abrupt-stop robots; random on/off. Fleet size, parameters and behavior can change at runtime through a controller API. Runs on a laptop or on EC2. |
| **AWS**       | Two Firehose streams (GZIP JSON and Parquet via a Glue schema) write to S3, partitioned by date and hour. EventBridge triggers a Lambda that checks Snowflake for newly at-risk robots and emails an SNS topic. IAM, bucket policy, lifecycle, logging, Glue, Lambda, EC2 and the schedule are all Terraform.  |
| **Snowflake** | Snowpipe loads raw records. Dynamic tables type and deduplicate them, build fleet marts, detect silent robots and compute ML features. A resource monitor caps credits.                                                                                                                                        |
| **ML**        | Logistic regression trained with Snowpark, registered in a table, and scored by a SQL view (no Python runtime needed at query time).                                                                                                                                                                           |
| **Dashboard** | A local Streamlit app: start and steer the simulator, see in plain words whether data is flowing through AWS and Snowflake, which robots went quiet or may overheat, and switch cloud parts on or off. Status checks use free metadata calls only. |
| **Alerting**  | Key-pair service user, credentials in Secrets Manager, a log table so each robot is announced once, at-least-once delivery.                                                                                                                                                                                    |

## Results

Dataset: about 1.6 million records across 10 simulator runs: seven 2-hour JSON-path runs of 30 robots (the six used for training contain 27 robots that wear out and trip an overtemp fault), a 10-minute mixed-fleet run, and two Parquet-path runs (one from EC2).


| Check                             | Result                                                                                                                                   |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| Ingestion                         | 0 dropped records and 0 retries in every laptop-launched run; records sent equal records published                                       |
| Silent-robot detection            | Mixed-fleet run of 20 robots: the 2 abrupt-stop robots were flagged, silent for 458 and 513 event-seconds                                |
| Failure warning (in Snowflake)    | 27 of 27 failing robots alerted before the fault, **12 to 27 minutes ahead, median about 20**                                            |
| False alarms                      | 2 of 153 healthy robots, both running at 84 °C, one degree under the trip point                                                         |
| Model vs a fixed temperature rule | Parity. At 2 false-alarm robots: model 19.8 min median warning, rule (temp >= 65 °C) 21.8 min, rule (>= 70 °C) 14.8 min                |
| Email alerting                    | First invocation flagged 5 robots and sent one email; the second invocation found 0 (dedupe works)                                       |
| EC2 producer                      | A 2-hour simulated run (209,742 records) delivered through the Parquet stream under an instance role, with no access keys on the machine |
| Parquet vs JSON.gz                | JSON.gz was smaller here: 27.0 vs 32.8 bytes per record (see `docs/DESIGN_TRADEOFFS.md` for why)                                         |

### Live re-test (December 2026)

The whole stack was rebuilt from Terraform and run end to end, then torn down:

- **JSON path (laptop):** 186,365 readings sent, 186,365 loaded into Snowflake, 0 missing.
- **Parquet path (EC2):** the first run lost 8,503 of 209,367 readings. The `missing_sequence_numbers` data check caught it, and the simulator's own counters matched to the reading. The cause was `AccessDeniedException`: the instance booted before its IAM policy existed. Fixed with an explicit dependency in `infra/aws/ec2.tf`. The rerun delivered 209,744 of 209,744.
- **Prediction:** all 10 robots that overheated were flagged 13 to 27 minutes ahead, with no false alarms.
- **Alerts:** the first Lambda call emailed about 10 robots; the second found 0.
- **Cost:** 0.31 Snowflake credits.

Evaluation is leave-one-run-out (every run is scored by a model that never saw it). AUC 0.997, average precision 0.86.

**Honest reading:** on this synthetic data, the learned model does not beat a well-tuned temperature threshold, and Parquet did not shrink the files. What the project demonstrates is the pipeline, the evaluation discipline, and the failure modes found along the way (see `docs/DESIGN_TRADEOFFS.md`).

## Repository layout

```
src/fleetpulse/     simulator: robot physics, behaviors, controller, sinks, CLI
analytics/          Snowpark session, training, pure-pandas model code
lambdas/            alert Lambda (EventBridge -> Snowflake -> SNS)
infra/aws/          Terraform: S3, Firehose (JSON + Parquet), Glue, IAM, Snowflake trust, alerting, EC2
snowflake/          numbered SQL scripts 01 to 15 (+ 99 pause/resume)
configs/            default fleet config, degradation scenarios
scripts/            scenario generator, Lambda build, secret upload
dashboard/          Streamlit app: live fleet monitor, pipeline status, simulator and cloud controls
tests/              66 tests (behaviors, robot physics, controller, Firehose sink, model, alert handler, dashboard)
docs/               design tradeoffs, runbook, dashboard guide, captured results
.github/workflows/  CI: tests on Python 3.11 and 3.12, Terraform fmt and validate
```

## Quick start

```bash
python3.11 -m venv env && source env/bin/activate
pip install -e ".[dev,aws,analytics]"
python -m pytest -q

# Simulator only, no cloud
fleetpulse behaviors
fleetpulse run -n 20 -b mixed_fleet -d 600 -t 60 -s jsonl -o data/demo.jsonl
```

The full cloud build, alerting setup and teardown are in `docs/runbook.md`.

## Cost

Controls used: a $10 AWS budget alert, a 5-credit Snowflake resource monitor, XS warehouse with 60-second auto-suspend, 14-day S3 lifecycle, dynamic-table lag of 5 minutes, alert schedule disabled by default, and an EC2 instance that stops itself when the run ends.

## Not built / roadmap

- Typed Parquet loading with `MATCH_BY_COLUMN_NAME` and a timestamp column (the current path loads Parquet into VARIANT, so the format's columnar benefit goes unused).
- Snowpipe Streaming for sub-minute latency (compared in the tradeoffs doc, not implemented).
- Private subnet and VPC endpoints for the EC2 producer.

## Limitations

Synthetic data with simple physics; only 27 failure events; per-robot self-baselining partly hides very fast wear (the baseline period can already include early degradation). The alert path was tested by replaying runs in bulk, so alert timestamps are event times, not live ones.

## Contact

Built by **Divam Trivedi**. Want to know more about how FleetPulse works, or talk about data science and robotics roles? Get in touch at [divam.trivedi@gmail.com](mailto:divam.trivedi@gmail.com).
