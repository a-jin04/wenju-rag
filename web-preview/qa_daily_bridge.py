"""Daily optional QA relay, within a single private workbench control directory."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime,timedelta,timezone
from hashlib import sha256
from pathlib import Path
import re
from uuid import uuid4

from local_manual import canonical,create_only,fixed_windows_path
from qa_local_exchange import LocalQueue,QueueResult,QueueTicket,epoch
from qa_provider import HOST,MODEL,ProviderUnavailable,valid_operator_secret,wire_fields
from shelf_answers import AnswerRejected,Draft,MAX_WIRE_BYTES,strict_json

LEASE_TTL_SECONDS=20
QUEUE_SECONDS=100
MAX_OPERATOR_ATTEMPTS=5
ID=re.compile(r"w[a-f0-9]{32}")
NONCE=re.compile(r"[a-f0-9]{32}")

def need(ok, reason):
    if not ok:
        raise AnswerRejected(reason)

def ts(value):
    d=datetime.fromisoformat(value)
    need(d.utcoffset()==timedelta(0),"use_utc_for_local_gate")
    return d

def read_local(path,cap):
    p=fixed_windows_path(path)
    need(p.is_file(),"not_the_local_relay_file")
    with p.open("rb") as h:
        return h.read(cap+1)

def update_regular(path,content):
    tmp=fixed_windows_path(path.with_name("staged-"+uuid4().hex),last_may_be_missing=True)
    dest=fixed_windows_path(path,last_may_be_missing=True)
    need(tmp.parent==dest.parent,"wrong_private_storage")
    create_only(tmp,content)
    try:
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)

@dataclass(frozen=True)
class OperatorRegistration:
    route: str
    provider: str
    expiry_utc: str
    renewed_utc: str

    @classmethod
    def from_packet(cls,p):
        need(type(p) is dict and set(p)=={"route","provider","expiry_utc","renewed_utc"} and
             type(p["route"]) is str and ID.fullmatch(p["route"]) and p["provider"]==MODEL,
             "unexpected_local_operator_lease")
        ts(p["expiry_utc"]);ts(p["renewed_utc"])
        return cls(**p)

class DailyAnswerBridge:
    """No requests leave this process. The confirmed minimal wire is ephemeral."""
    routes_publicly_documents_one_fixed_provider=True

    def __init__(self,control: Path,*, clock=epoch):
        self.control=fixed_windows_path(control)
        need(self.control.is_dir(),"answer_control_directory_missing")
        self.area=fixed_windows_path(self.control/"daily-qa",last_may_be_missing=True)
        self.area.mkdir(exist_ok=True)
        self.notice=fixed_windows_path(self.area/"worker-availability.json",last_may_be_missing=True)
        self.clock=clock
        self.queue=LocalQueue(self.area,route=self.available_for,expiry=QUEUE_SECONDS,clock=clock,on_queue=self._stage)

    def registration(self):
        try:
            ent=OperatorRegistration.from_packet(strict_json(read_local(self.notice,1000),1000))
            now=self.clock()
            delay=(now-ts(ent.renewed_utc)).total_seconds()
            return ent if 0<=delay<=LEASE_TTL_SECONDS and now<ts(ent.expiry_utc) else None
        except (AnswerRejected,OSError,ValueError,TypeError):
            return None

    def available_for(self,draft):
        if not isinstance(draft,Draft):
            return None
        state=self.registration()
        if state is None:
            return None
        try:
            wire_fields(draft.wire)
        except (AnswerRejected,ValueError,TypeError):
            return None
        return state.route

    def offer_binding(self,draft):
        return self.available_for(draft)

    def offer(self,draft):
        return self.offer_binding(draft) is not None

    def _dispatch_file(self,nonce,kind):
        need(type(nonce) is str and NONCE.fullmatch(nonce) and kind in {"payload","ready"},"invalid_dispatch_storage")
        return fixed_windows_path(self.queue.dir/f"dispatch-{kind}-{nonce}",last_may_be_missing=True)

    def take_payload(self,ticket):
        raw=read_local(self._dispatch_file(ticket.nonce,"payload"),MAX_WIRE_BYTES)
        need(len(raw)<=MAX_WIRE_BYTES and sha256(raw).hexdigest()==ticket.wire_sha256,"approved_excerpt_changed")
        sealed=read_local(self._dispatch_file(ticket.nonce,"ready"),128)
        need(sealed==ticket.wire_sha256.encode("ascii"),"incomplete_local_release_seal")
        wire_fields(raw)
        return raw

    def scrub(self,ticket):
        for name in ("ready","payload"):
            self._dispatch_file(ticket.nonce,name).unlink(missing_ok=True)

    def _stage(self,queue,ticket,draft):
        try:
            need(self.available_for(draft)==ticket.route and queue.pending(ticket),"registered_helper_changed")
            create_only(self._dispatch_file(ticket.nonce,"payload"),draft.wire)
            need(queue.pending(ticket),"request_canceled_before_publish")
            # Publication is the last operation; an immediate claimed state
            # must not be mistaken for a failed submit.
            create_only(self._dispatch_file(ticket.nonce,"ready"),ticket.wire_sha256.encode("ascii"))
        except (AnswerRejected,OSError,ValueError):
            queue.cancel(ticket)
            self.scrub(ticket)
            raise AnswerRejected("unreleased_preview") from None

    def submit_reviewed(self,service,scope,question,draft,reviewed_binding):
        need(type(reviewed_binding) is str and self.available_for(draft)==reviewed_binding,
             "configured_helper_changed_after_preview")
        return self.queue.submit(service,scope,question,draft)

    def cancel(self,ticket):
        outcome=self.queue.cancel(ticket)
        if outcome=="cancelled":
            self.scrub(ticket)
        return outcome

    def receive(self,ticket):
        ans=self.queue.receive(ticket)
        if ans.state in {"expired","cancelled"}:
            d=self.queue._file(ticket.nonce,"decision")
            if d.is_file():
                row=strict_json(read_local(d,3800),3800)
                if row.get("mode")=="cancelled":
                    self.scrub(ticket)
        return ans

    def sweep_expired(self):
        for ticket in self.iter_released():
            if self.queue.expired(ticket):
                try:
                    self.cancel(ticket)
                    self.scrub(ticket)
                except (AnswerRejected,OSError,ValueError):
                    pass

    def iter_released(self):
        # Only the exact private control directory, never another folder or a user document.
        for f in sorted(self.queue.dir.glob("dispatch-ready-*")):
            nonce=f.name.removeprefix("dispatch-ready-")
            if NONCE.fullmatch(nonce):
                try:
                    yield self.queue.ticket(nonce)
                except (AnswerRejected,OSError,ValueError):
                    continue

class RegisteredOperator:
    """Only the manual helper (or a socket-free fake) drives this worker state."""
    def __init__(self,bridge: DailyAnswerBridge,*,max_attempts:int,minutes:int,mode,active_session,same_revision,transport):
        need(type(max_attempts) is int and 1<=max_attempts<=MAX_OPERATOR_ATTEMPTS and
             type(minutes) is int and 1<=minutes<=20 and
             mode in {"official_deepseek","offline_test_double"},"unbounded_manual_worker")
        self.bridge=bridge
        self.route="w"+uuid4().hex
        self.expiry=bridge.clock()+timedelta(minutes=minutes)
        self.max_attempts=max_attempts
        self.active_session=active_session
        self.same_revision=same_revision
        self.transport=transport
        self.mode=mode
        self.attempts=0

    def live(self):
        return self.bridge.clock()<self.expiry and self.attempts<self.max_attempts and self.active_session()

    def announce(self):
        need(self.live(),"owner_or_operator_window_is_no_longer_current")
        update_regular(self.bridge.notice,canonical({"route":self.route,"provider":MODEL,
                        "expiry_utc":self.expiry.isoformat(),"renewed_utc":self.bridge.clock().isoformat()}))

    def gone(self):
        if not self.bridge.notice.exists():
            return
        try:
            u=OperatorRegistration.from_packet(strict_json(read_local(self.bridge.notice,1000),1000))
            if u.route==self.route:
                self.bridge.notice.unlink(missing_ok=True)
                for t in self.bridge.iter_released():
                    if t.route==self.route:
                        self.bridge.cancel(t)
        except (AnswerRejected,OSError,ValueError):
            pass

    def _this_lease(self):
        row=self.bridge.registration()
        return row is not None and row.route==self.route and self.live()

    def visit(self,ticket: QueueTicket,key):
        # This cannot dispatch receipts from another operator, even the same
        # provider on a freshly opened console. Every new lease requires review.
        q=self.bridge.queue
        if ticket.route!=self.route:
            if q.expired(ticket):
                self.bridge.cancel(ticket)
                self.bridge.scrub(ticket)
            return "other_operator"
        if not self._this_lease() or not q.pending(ticket):
            if q.expired(ticket):
                self.bridge.cancel(ticket)
                self.bridge.scrub(ticket)
            return "not_pending"
        if not self.same_revision(ticket):
            self.bridge.cancel(ticket)
            return "stale_document"
        try:
            blob=self.bridge.take_payload(ticket)
        except (AnswerRejected,OSError,ValueError):
            self.bridge.cancel(ticket)
            return "wire_rejected"
        if not q.claim(ticket,self.mode):
            self.bridge.scrub(ticket)
            return "cancelled"
        self.bridge.scrub(ticket)
        if not self._this_lease() or q.expired(ticket) or not self.same_revision(ticket):
            q.finish(ticket,self.mode,"rejected",reason="answer_failed_check")
            return "stale_after_claim"
        if not valid_operator_secret(key):
            q.finish(ticket,self.mode,"blocked",reason="missing_configuration")
            return "missing_configuration"
        self.attempts+=1
        try:
            result=self.transport.send_once(blob,key)
        except ProviderUnavailable:
            q.finish(ticket,self.mode,"failed",reason="provider_failure")
            return "failed_no_retry"
        if not self.active_session() or not self.same_revision(ticket) or q.expired(ticket):
            q.finish(ticket,self.mode,"rejected",reason="answer_failed_check")
            return "answer_late_or_context_changed"
        q.finish(ticket,self.mode,"received",reply=result)
        return "received"
