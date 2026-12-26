"""Local, bounded handoff. Browser does not own credentials or an outbound socket."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

from local_manual import canonical, create_only, fixed_windows_path
from shelf_answers import AnswerRejected, Draft, MAX_REPLY_BYTES, strict_json
from shelf_store import is_id

SLOT = re.compile(r"[a-f0-9]{32}")
HASH = re.compile(r"[a-f0-9]{64}")
ROUTE = re.compile(r"[a-z][a-z0-9_-]{0,35}")

def _ok(ok, reason):
    if not ok:
        raise AnswerRejected(reason)

def epoch():
    return datetime.now(timezone.utc)

def _read(path, cap=16_000):
    p = fixed_windows_path(path)
    _ok(p.is_file(), "not_a_local_request_record")
    with p.open("rb") as f:
        return strict_json(f.read(cap+1),cap)

@dataclass(frozen=True)
class QueueTicket:
    nonce: str
    scope: str
    identity: str
    revision: int
    wire_sha256: str
    route: str
    expires_utc: str

    def packet(self):
        return {k:getattr(self,k) for k in ("nonce","scope","identity","revision","wire_sha256","route","expires_utc")}

    @classmethod
    def from_packet(cls,value):
        _ok(type(value) is dict and set(value)=={"nonce","scope","identity","revision","wire_sha256","route","expires_utc"},
            "bad_local_record")
        try:
            cut = datetime.fromisoformat(value["expires_utc"])
            fields = (type(value["nonce"]) is str and SLOT.fullmatch(value["nonce"]) and
                      is_id(value["scope"]) and is_id(value["identity"]) and
                      type(value["revision"]) is int and value["revision"]>=0 and
                      type(value["wire_sha256"]) is str and HASH.fullmatch(value["wire_sha256"]) and
                      type(value["route"]) is str and ROUTE.fullmatch(value["route"]) and
                      cut.tzinfo == timezone.utc)
        except (TypeError,ValueError):
            fields = False
        _ok(fields,"malformed_local_approval")
        return cls(**value)

@dataclass(frozen=True)
class QueueResult:
    mode: str
    state: str
    reason: str = ""
    reply: bytes = b""

class LocalQueue:
    """Store only a consent digest, not the private question, excerpt, or credential.

    This broker cannot call a model. An independently configured worker must
    resolve the request against the current local shelf, verify the exact wire,
    claim it once, and comply with its own data and authorization scope.
    """
    def __init__(self, work: Path, *, route, expiry=120, on_queue=None, clock=epoch):
        _ok(type(expiry) is int and 20<=expiry<=300, "unbounded_queue_window")
        self.work = fixed_windows_path(work)
        self.dir = fixed_windows_path(self.work/"approved-local-queue",last_may_be_missing=True)
        self.dir.mkdir(exist_ok=True)
        self.clock, self.route, self.expiry, self.on_queue = clock, route, expiry, on_queue

    def _file(self, nonce, kind):
        _ok(type(nonce) is str and SLOT.fullmatch(nonce) and kind in {"request","decision","result"},
            "invalid_local_queue_path")
        return fixed_windows_path(self.dir/f"{kind}-{nonce}.json",last_may_be_missing=True)

    def _actual_route(self, draft):
        if not isinstance(draft,Draft):
            return None
        name = self.route(draft)
        return name if type(name) is str and ROUTE.fullmatch(name) else None

    def offer(self, draft):
        return self._actual_route(draft) is not None

    def ticket(self, nonce):
        return QueueTicket.from_packet(_read(self._file(nonce,"request"),2800))

    def submit(self, service, scope, question, draft):
        route=self._actual_route(draft)
        _ok(route and service.check_current(scope,question,draft),"stale_or_unavailable_confirmation")
        t=draft.turn
        record=QueueTicket(t.nonce,t.scope,t.identity,t.revision,draft.wire_sha256,route,
                           (self.clock()+timedelta(seconds=self.expiry)).isoformat())
        QueueTicket.from_packet(record.packet())
        try:
            create_only(self._file(record.nonce,"request"),canonical(record.packet()))
        except FileExistsError:
            raise AnswerRejected("this_preview_has_already_been_used") from None
        if self.on_queue is not None:
            self.on_queue(self,record,draft)
        return record

    def _matching(self,ticket):
        return isinstance(ticket,QueueTicket) and self.ticket(ticket.nonce)==ticket

    def expired(self,t):
        return self.clock()>=datetime.fromisoformat(t.expires_utc)

    def _mark(self,t,mode):
        _ok(self._matching(t),"mismatched_consent")
        try:
            create_only(self._file(t.nonce,"decision"),canonical({"ticket":t.packet(),"mode":mode}))
        except FileExistsError:
            return False
        return True

    def cancel(self,t):
        if not isinstance(t,QueueTicket):
            return "nothing"
        return "cancelled" if self._mark(t,"cancelled") else "already_decided"

    def claim(self,t,mode):
        _ok(mode in {"official_deepseek","offline_test_double"} and not self.expired(t),"expired_or_unknown_worker")
        return self._mark(t,mode)

    def pending(self,t):
        return self._matching(t) and not self.expired(t) and not self._file(t.nonce,"decision").exists()

    def finish(self,t,mode,state,*,reason="",reply=b""):
        _ok(self._matching(t) and _read(self._file(t.nonce,"decision"))=={"ticket":t.packet(),"mode":mode},
            "wrong_local_dispatch")
        allowed={"received":"","blocked":"missing_configuration","failed":"provider_failure","rejected":"answer_failed_check"}
        _ok(state in allowed and allowed[state]==reason and type(reply) is bytes and
            ((state=="received")==bool(reply)) and len(reply)<=MAX_REPLY_BYTES,"unbounded_local_result")
        create_only(self._file(t.nonce,"result"),canonical({"ticket":t.packet(),"mode":mode,"state":state,
                  "reason":reason,"reply":reply.decode("utf-8")}))

    def receive(self,t):
        _ok(self._matching(t),"stale_receipt")
        p=self._file(t.nonce,"result")
        if p.is_file():
            row=_read(p)
            _ok(type(row) is dict and set(row)=={"ticket","mode","state","reason","reply"} and row["ticket"]==t.packet()
                  and row["mode"] in {"official_deepseek","offline_test_double"} and
                  type(row["reply"]) is str and len(row["reply"].encode("utf-8"))<=MAX_REPLY_BYTES and
                  _read(self._file(t.nonce,"decision"))=={"ticket":t.packet(),"mode":row["mode"]},
                  "result_mismatch")
            return QueueResult(row["mode"],row["state"],row["reason"],row["reply"].encode("utf-8"))
        decision=self._file(t.nonce,"decision")
        if decision.is_file() and _read(decision).get("mode")=="cancelled":
            return QueueResult("local","cancelled")
        if self.expired(t):
            if not decision.exists():
                self.cancel(t)
            return QueueResult("local","expired")
        return QueueResult("local","pending")
