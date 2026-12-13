"""Restart-safe intake claims and timestamped samples for the locked ONDS campaign."""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json

from review.journal import Journal
from review.source_timing import Mode, VisibilitySample, assess_visibility, capture_visibility


class Campaign:
    def __init__(self, path, plan, design_bytes, design_digest):
        if sha256(design_bytes).hexdigest() != design_digest:
            raise ValueError("design_changed")
        design = json.loads(design_bytes)
        self.plan = plan
        self.intakes = {}
        self.polls = {}
        for point, spec in zip(plan.checkpoints, design["checkpoints"], strict=True):
            if point.at != datetime.fromisoformat(spec["decision_utc"]):
                raise ValueError("wrong_checkpoint")
            self.intakes[point.at] = datetime.fromisoformat(spec["ingestion_utc"])
            for offset in design["polling_offsets_seconds"]:
                self.polls[point.at + timedelta(seconds=offset)] = point
        self.duration = timedelta(seconds=design["acquisition"]["open_seconds"])
        if (design["acquisition"]["attempts_per_checkpoint"] != 1
                or design["acquisition"]["repeat_on_missed_window"] is not False
                or design["orders_allowed"] != 0):
            raise ValueError("unsafe_campaign")
        self.log = Journal(path, [design_digest, plan.fingerprint, plan.mode.value])

    def claim(self, decision, now):
        """Commit before dispatch. An ambiguous crash consumes the attempt."""
        start = self.intakes[decision]
        if not start <= now < start + self.duration:
            return False
        return self.log.append("claim", start.isoformat(), {"decision": decision})

    def dispatch(self, decision, now, ingest):
        """One callback per window. Failure after claiming requires manual reconciliation."""
        if not self.claim(decision, now):
            return False
        result = ingest()
        if (result["status"] != "stored" or result["source"] != self.plan.source
                or result["replayed"] is not False or type(result["request_id"]) is not str
                or not result["request_id"] or type(result["rows"]) is not int or result["rows"] < 1):
            raise ValueError("unverified_intake")
        key = self.intakes[decision].isoformat()
        return self.log.append("stored", key, {"request": result["request_id"], "rows": result["rows"]})

    def _check_request(self, decision, receipt):
        key = self.intakes[decision].isoformat()
        stored = self.log.records("stored").get(key)
        if stored is None:
            raise ValueError("missing_intake_receipt")
        stream, = json.loads(receipt)["streams"]
        if stream["prices"][-1]["request_id"] != stored["request"]:
            raise ValueError("latest_session_request_mismatch")

    def poll(self, scheduled, now, *, connection=None, stream=None, controlled=None):
        point = self.polls[scheduled]
        if not scheduled <= now <= point.at + self.plan.observation_window:
            raise ValueError("outside_poll_window")
        claim = self.intakes[point.at].isoformat()
        if claim not in self.log.records("claim"):
            return False
        # Equal instants share a journal key across workers and restarts.
        scheduled = scheduled.astimezone(timezone.utc)
        slot = scheduled.isoformat()
        if not self.log.append("poll", slot, {"scheduled": scheduled}):
            return False
        if self.plan.mode is Mode.OBSERVED:
            if controlled is not None:
                raise ValueError("fixture_in_observed_run")
            sample = capture_visibility(connection, self.plan, point, stream)
            self._check_request(point.at, sample.archive_receipt)
        else:
            sample = controlled
        if sample is None:
            return False
        need, = point.requirements
        if (sample.mode != self.plan.mode or sample.plan_fingerprint != self.plan.fingerprint
                or sample.decision_at != point.at or sample.sessions != need.sessions
                or sample.instrument != need.instrument or sample.confirmed_at < now
                or sample.confirmed_at > point.at + self.plan.observation_window):
            raise ValueError("sample_outside_checkpoint")
        return self.log.append("sample", slot, dict(
            at=point.at, confirmed=sample.confirmed_at, sessions=sample.sessions,
            source=sample.source, config=sample.config_version, contract=sample.contract_hash,
            instrument=sample.instrument, evidence=sample.evidence_ref, documents=sample.request_documents,
            receipt=sample.archive_receipt.hex() if sample.archive_receipt is not None else None))

    def report(self, **kwargs):
        samples = []
        for record in self.log.records("sample").values():
            if self.plan.mode is Mode.OBSERVED:
                self._check_request(datetime.fromisoformat(record['at']), bytes.fromhex(record['receipt']))
            samples.append(VisibilitySample(
                self.plan.mode, self.plan.fingerprint, datetime.fromisoformat(record["at"]),
                record["instrument"], record["source"], record["config"], record["contract"],
                tuple(map(date.fromisoformat, record["sessions"])), datetime.fromisoformat(record["confirmed"]),
                record["evidence"], bytes.fromhex(record["receipt"]) if record["receipt"] is not None else None,
                tuple(record["documents"])))
        return assess_visibility(self.plan, tuple(samples), **kwargs)
