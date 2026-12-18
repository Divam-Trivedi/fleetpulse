"""Gathers the raw readings that status.evaluate turns into status lines. Everything here is metadata-only
(SHOW commands, SYSTEM$PIPE_STATUS, CloudWatch, describe calls), so polling does not wake the Snowflake warehouse."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

from . import infra


def _iso(s: str | None):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None
    except ValueError:
        return None

def _missing(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}"
    return any(k in text for k in ("ResourceNotFound", "NoSuchBucket", "404", "Not Found"))

def collect_aws(c: SimpleNamespace, bucket: str | None = None) -> dict:
    """About ten independent read-only calls. They run in parallel (boto3 clients are thread-safe): one after
    another they took 7 to 8 seconds, which made the status cards trail what had just happened."""
    out: dict = {"firehose": {}, "bucket": None, "lambda": None, "rule": None, "ec2": None, "error": None}
    errors: list[str] = []

    def guard(fn):
        try:
            return fn()
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {str(exc)[:100]}")
            return None

    def stream_status(name: str) -> str:
        try:
            return c.firehose.describe_delivery_stream(DeliveryStreamName=name)["DeliveryStreamDescription"]["DeliveryStreamStatus"]
        except Exception as exc:
            if "ResourceNotFound" in type(exc).__name__ or "ResourceNotFound" in str(exc):
                return "NOT_FOUND"
            raise

    def exists(fn):
        """True if found, False if missing, None (and an error) if it could not be checked."""
        try:
            fn()
            return True
        except Exception as exc:
            if _missing(exc):
                return False
            errors.append(f"{type(exc).__name__}: {str(exc)[:100]}")
            return None

    jobs = {"rule": lambda: guard(lambda: infra.rule_state(c.events)),
            "lambda": lambda: exists(lambda: c.lam.get_function(FunctionName=infra.LAMBDA)),
            "ec2": lambda: guard(lambda: infra.find_instance(c.ec2))}
    if bucket:
        jobs["bucket"] = lambda: exists(lambda: c.s3.head_bucket(Bucket=bucket))
    for stream in infra.STREAMS:
        jobs[(stream, "status")] = lambda s=stream: guard(lambda: stream_status(s))
        jobs[(stream, "incoming_5m")] = lambda s=stream: guard(lambda: infra.firehose_metric(c.cw, s, "IncomingRecords", 5)) or 0
        jobs[(stream, "delivered_10m")] = lambda s=stream: guard(lambda: infra.firehose_metric(c.cw, s, "DeliveryToS3.Records", 10)) or 0
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = dict(zip(jobs, pool.map(lambda f: f(), jobs.values())))
    for key, val in results.items():
        if isinstance(key, tuple):
            out["firehose"].setdefault(key[0], {})[key[1]] = val
        else:
            out[key] = val
    out["firehose"] = {s: out["firehose"][s] for s in infra.STREAMS}      # keep JSON before Parquet
    out["error"] = errors[0] if errors else None
    return out


def collect_snowflake(sf, db: str = "FLEETPULSE") -> dict:
    out: dict = {"warehouse": None, "pipes": {}, "tables": {}, "raw_rows": None, "error": None}

    def rows(sql: str) -> list[dict]:
        return [r.as_dict() for r in sf.sql(sql).collect()]

    try:
        wh = rows(f"SHOW WAREHOUSES LIKE '{db}_WH'")
        out["warehouse"] = wh[0].get("state") if wh else None
        for t in rows(f"SHOW DYNAMIC TABLES IN DATABASE {db}"):
            out["tables"][t["name"]] = {"rows": int(t.get("rows") or 0), "state": t.get("scheduling_state"), "data_ts": t.get("data_timestamp")}
        raw = rows(f"SHOW TABLES LIKE 'TELEMETRY_RAW' IN SCHEMA {db}.RAW")
        out["raw_rows"] = int(raw[0].get("rows") or 0) if raw else None
        for p in rows(f"SHOW PIPES IN DATABASE {db}"):
            name = p["name"]
            try:
                st = json.loads(sf.sql(f"SELECT SYSTEM$PIPE_STATUS('{db}.{p.get('schema_name', 'RAW')}.{name}')").collect()[0][0])
                out["pipes"][name] = {"state": st.get("executionState"), "pending": int(st.get("pendingFileCount") or 0),
                                      "last_ingested": _iso(st.get("lastIngestedTimestamp"))}
            except Exception as exc:       # usually a missing MONITOR grant: affects this pipe only, not the connection
                out["pipes"][name] = {"state": "UNKNOWN", "pending": 0, "last_ingested": None, "error": str(exc).splitlines()[0][:100]}
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}"
    return out


def snapshot(sim_status: dict | None, aws: dict | None, sf: dict | None) -> dict:
    return {
        "ts": datetime.now(timezone.utc).timestamp(),
        "sim": {"running": True, "total": sim_status["total_published"], "sink": sim_status.get("sink_type"),
                "dropped": int((sim_status.get("sink_stats") or {}).get("dropped") or 0)}
               if sim_status else {"running": False, "total": None},
        "aws": aws,
        "sf": sf,
    }
