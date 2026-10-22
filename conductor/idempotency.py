"""Request idempotency. Same id and payload replays; a different payload is rejected."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from conductor.errors import ConductorError
from conductor.ledger import Ledger
from conductor.models import check_request_id, payload_hash

T = TypeVar("T")


class IdempotencyStore:
    def __init__(self, ledger: Ledger, owner_scope: str):
        self.ledger = ledger
        self.owner_scope = owner_scope

    def run(self, tool: str, request_id: str, payload: dict, effect: Callable[[], T]) -> T:
        check_request_id(request_id)
        digest = payload_hash({"tool": tool, "payload": payload})
        state = self.ledger.reserve_request(self.owner_scope, request_id, digest, tool)
        if state["mode"] == "replay":
            return self._unwrap(state["stored"])
        if state["mode"] == "wait":
            return self._unwrap(self.ledger.wait_result(self.owner_scope, request_id))
        try:
            result = effect()
        except ConductorError as exc:
            self.ledger.finish_request(self.owner_scope, request_id, {"ok": False, "error": exc.to_dict()})
            raise
        except Exception as exc:
            wrapped = ConductorError("internal", str(exc))
            self.ledger.finish_request(
                self.owner_scope,
                request_id,
                {"ok": False, "error": wrapped.to_dict()},
            )
            raise wrapped from exc
        self.ledger.finish_request(self.owner_scope, request_id, {"ok": True, "result": result})
        return result

    @staticmethod
    def _unwrap(stored: dict):
        if not stored.get("ok"):
            err = stored.get("error") or {"error": "internal", "message": "未知失败"}
            raise ConductorError(err["error"], err["message"])
        return stored["result"]
