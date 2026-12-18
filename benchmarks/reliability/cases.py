"""Fixed expectations, independent of the delivery and retry implementations."""

import hashlib
import json
from dataclasses import asdict, dataclass, field

from benchmarks.reliability.profiles import TOOLS, arguments


@dataclass(frozen=True)
class Case:
    profile: str
    group: str
    name: str
    expected: str
    events: tuple[str | int, ...] = ()
    limit: int = 3
    changes: dict = field(default_factory=dict)

    @property
    def args(self):
        return arguments(self.profile, "INC-47") | self.changes

    @property
    def id(self):
        return f"{self.profile}/{self.group}/{self.name}"


def invalid(profile):
    # These cases test the tool boundary even if a malformed plan reached execution.
    destination = {
        "webhook": "url",
        "slack_notification": "webhook_url",
        "pagerduty_incident": "routing_key",
    }[TOOLS[profile]]
    wrong_type = {
        "webhook": {"payload": ["not a map"]},
        "slack_notification": {"message": ["x"]},
        "pagerduty_incident": {"summary": 503},
    }[TOOLS[profile]]
    bad_value = {
        "post": {"method": "PATCH"},
        "get": {"method": "DELETE"},
        "slack": {"severity": "fatal"},
        "trigger": {"action": "erase"},
        "acknowledge": {"dedup_key": ""},
        "resolve": {"dedup_key": "   "},
    }[profile]
    return {
        "timeout-zero": {"timeout_seconds": 0},
        "timeout-high": {"timeout_seconds": 31},
        "wrong-target": {destination: "https://other.example.invalid"},
        "extra-field": {"headers": {"Authorization": "discard"}},
        "wrong-type": wrong_type,
        "bad-operation": bad_value,
    }


def cases():
    for profile in TOOLS:
        # The tuple lists exactly the allowed attempts. Extra or missing I/O fails the case.
        for name, limit, expected, events in (
            ("floor", 0, "not_sent", ("PoolTimeout",)),
            ("once", 1, "not_sent", ("ConnectTimeout",)),
            ("second-ok", 2, "accepted", ("PoolTimeout", "ack")),
            ("two-spent", 2, "not_sent", ("ConnectError", "ConnectTimeout")),
            ("fourth-ok", 4, "accepted", ("ConnectError", "ConnectTimeout", "PoolTimeout", "ack")),
            ("four-spent", 4, "not_sent", ("ConnectError", "PoolTimeout") * 2),
            ("fifth-ok", 5, "accepted", ("ConnectTimeout", "PoolTimeout") * 2 + ("ack",)),
            ("ceiling", 9, "not_sent", ("ConnectError",) * 5),
        ):
            yield Case(profile, "budget", name, expected, events, limit)
        # Once a request may have reached the receiver, even a generous budget cannot retry.
        for fault in (
            "WriteError",
            "WriteTimeout",
            "ReadError",
            "ReadTimeout",
            "RemoteProtocolError",
            "ProxyError",
        ):
            yield Case(profile, "uncertain", fault, "unknown", ("ConnectError", fault), 5)
        for status in (301, 408, 409, 429, 502):
            yield Case(profile, "http", str(status), "rejected", ("PoolTimeout", status), 4)
        for name, changes in invalid(profile).items():
            yield Case(profile, "validation", name, "not_sent", changes=changes)
        for mode in ("other-owner", "missing-id", "wrong-id"):
            yield Case(profile, "approval", mode, "needs_review")
        for mode in ("edited-args", "changed-target"):
            yield Case(profile, "approval", mode, "failed")
        yield Case(profile, "approval", "resumed", "completed", ("ConnectTimeout", "ack"))

    # Exercise protocol-specific acknowledgements separately from bare HTTP statuses.
    for profile, examples in {
        "slack": {
            "padded": (" ok\n", True),
            "json": ('{"ok":true}', True),
            "missing-ok": ("{}", False),
            "number": ('{"ok":1}', False),
            "string": ('{"ok":"true"}', False),
            "quoted": ('"ok"', False),
            "invalid-json": ('{"ok":', False),
        },
        "trigger": {
            "receipt": ('{"status":"success","dedup_key":"INC-47"}', True),
            "missing-status": ('{"message":"OK"}', False),
            "case-sensitive": ('{"status":"SUCCESS"}', False),
            "error": ('{"status":"invalid event"}', False),
            "array": ('[{"status":"success"}]', False),
            "null": ('{"status":null}', False),
            "html": ("<html>OK</html>", False),
        },
    }.items():
        for name, (body, accepted) in examples.items():
            yield Case(profile, "ack", name, "accepted" if accepted else "rejected", (body,))


def digest(matrix):
    records = [{**asdict(c), "args": c.args, "tool": TOOLS[c.profile]} for c in matrix]
    return hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()
