"""Load and validate the synthetic trace (01a_trace.csv).

The data is deliberately imperfect, like real data. Problems found and how
each is handled (the replay prints this data report):

1. Non-UTC timestamps with offsets (+01:00, -07:00)
   -> normalized to UTC.
2. Rows are not sorted by time
   -> stably sorted by UTC time before replay.
3. Exactly duplicate rows (some only identical after timezone normalization)
   -> a client_key is derived from the *full normalized row*, so the
      broker's idempotency (requirement 1) suppresses the second occurrence.
      Rows with the same spec but different actual minutes are treated as
      distinct jobs (no evidence they are the same submission).
4. Invalid GPU counts (16, 3 - the contract is 1/2/4/8)
   -> row rejected at validation, like the real API would reject it.
"""
from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.domain.models import JobState, Priority

VALID_GPUS = (1, 2, 4, 8)


@dataclass
class TraceRow:
    submitted_at: float   # virtual seconds (60s warm-up + offset from trace start)
    team: str
    gpus: int
    est_minutes: float
    actual_minutes: float
    priority: Priority
    outcome: JobState
    row_no: int
    client_key: str


@dataclass
class TraceDataReport:
    total_rows: int = 0
    accepted: int = 0
    duplicates: int = 0  # rows suppressed as duplicate client_keys
    non_utc: int = 0     # timestamps that carried a timezone offset
    out_of_order: int = 0
    rejected: list[tuple[int, str]] = field(default_factory=list)


def load_trace(path: str) -> tuple[list[TraceRow], TraceDataReport, float]:
    """Parse the CSV. Returns (rows sorted by time, data report, epoch).

    The epoch is the Unix time of the earliest UTC timestamp; row times are
    virtual seconds starting 60s before the first submission (warm-up).
    """
    rep = TraceDataReport()
    parsed: list[dict] = []

    with open(path, newline="", encoding="utf-8") as f:
        for row_no, line in enumerate(csv.DictReader(f), start=2):
            rep.total_rows += 1

            try:
                ts = datetime.fromisoformat(line["submitted_at"].strip())
            except (ValueError, KeyError):
                rep.rejected.append((row_no, f"unparseable timestamp {line.get('submitted_at')!r}"))
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts.utcoffset() != timedelta(0):
                rep.non_utc += 1
            utc = ts.astimezone(timezone.utc)

            try:
                team = line["team"].strip()
                gpus = int(line["gpus"])
                est = float(line["estimated_minutes"])
                actual = float(line["actual_minutes"])
                priority = Priority(line["priority"].strip().lower())
                outcome = JobState(line["outcome"].strip().lower())
            except (ValueError, KeyError):
                rep.rejected.append((row_no, "bad field value"))
                continue
            if not team:
                rep.rejected.append((row_no, "empty team"))
                continue
            if gpus not in VALID_GPUS:
                rep.rejected.append((row_no, f"invalid gpus={gpus} (contract: 1/2/4/8)"))
                continue
            if outcome not in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED):
                rep.rejected.append((row_no, f"invalid outcome {outcome.value!r}"))
                continue

            # client_key = fingerprint of the full normalized row (see docstring)
            raw_key = f"{utc.isoformat()}|{team}|{gpus}|{est}|{actual}|{priority.value}|{outcome.value}"
            parsed.append({
                "utc": utc, "team": team, "gpus": gpus, "est": est, "actual": actual,
                "priority": priority, "outcome": outcome, "row_no": row_no,
                "client_key": hashlib.sha1(raw_key.encode()).hexdigest(),
            })

    if not parsed:
        return [], rep, 0.0

    # out-of-order detection (on the original file order)
    last = None
    for p in parsed:
        if last is not None and p["utc"] < last:
            rep.out_of_order += 1
        last = p["utc"]

    epoch = min(p["utc"] for p in parsed).timestamp()
    parsed.sort(key=lambda p: p["utc"])  # stable: ties keep file order

    seen: set[str] = set()
    rows: list[TraceRow] = []
    for p in parsed:
        rep.duplicates += p["client_key"] in seen
        seen.add(p["client_key"])
        virtual = 60.0 + (p["utc"].timestamp() - epoch)  # 60s of warm-up
        rows.append(TraceRow(
            submitted_at=virtual, team=p["team"], gpus=p["gpus"], est_minutes=p["est"],
            actual_minutes=p["actual"], priority=p["priority"], outcome=p["outcome"],
            row_no=p["row_no"], client_key=p["client_key"],
        ))
    rep.accepted = len(rows)
    return rows, rep, epoch
