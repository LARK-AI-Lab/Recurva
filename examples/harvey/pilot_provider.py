"""Account individual HTTP attempts in the existing Harvey pilot RMB ledger."""

import hashlib
import json
import time
import uuid

from recurva.models import OpenAIProvider


class PilotProvider(OpenAIProvider):
    def __init__(self, *, ledger, accounting, byte_limit, **kwargs):
        super().__init__(**kwargs)
        self.ledger = ledger
        self.accounting = accounting
        self.byte_limit = byte_limit

    def _post(self, request, timeout):
        size = len(request.data)
        if size > self.byte_limit:
            raise self.accounting.BudgetError("request byte guard exceeded")
        body = json.loads(request.data)
        amount = self.accounting.cost_micro(
            max(262144, size + 8192), body["max_tokens"], model=self.model
        )
        operation = f"team-harvey:{uuid.uuid4().hex}"
        metadata = {
            "model": self.model,
            "request_bytes": size,
            "request_sha256": hashlib.sha256(request.data).hexdigest(),
        }
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self.accounting._account(db, self.ledger.limit, require_available=False)
            if state["remaining_micro"] < amount:
                raise self.accounting.BudgetError("RMB budget exhausted")
            db.execute(
                "INSERT INTO calls(id,state,reserve,metadata) VALUES (?, 'reserved', ?, ?)",
                (operation, amount, json.dumps(metadata)),
            )
        started = time.monotonic()
        try:
            payload = super()._post(request, timeout)
            usage = payload.get("usage") or {}
            if not all(type(usage.get(k)) is int for k in ("prompt_tokens", "completion_tokens")):
                raise ValueError("missing terminal provider usage")
            if usage["prompt_tokens"] <= 0 or usage["completion_tokens"] < 0:
                raise ValueError("invalid terminal provider usage")
            self.ledger.settle(operation, usage, payload.get("id"))
        except BaseException as error:
            self.ledger.failed(
                operation, type(error).__name__, {"failed_s": time.monotonic() - started}
            )
            self.ledger.account_unknown(operation, "Harvey H1 per-attempt conservative accounting")
            raise
        return payload
