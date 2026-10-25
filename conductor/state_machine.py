"""Task status machine. completed is not accepted."""

from conductor.errors import ConductorError

ALLOWED = {
    ("ready", "pending"),
    ("dispatched", "blocked"),
    ("dispatched", "failed"),
    ("running", "failed"),
    ("blocked", "failed"),
    ("blocked", "ready"),
    ("failed", "ready"),
    ("failed", "cancelled"),
    ("cancelled", "ready"),
    ("dispatched", "cancelling"),
    ("running", "cancelling"),
    ("blocked", "cancelling"),
    ("cancelling", "cancelled"),
    ("pending", "ready"),
    ("pending", "cancelled"),
    ("ready", "dispatched"),
    ("ready", "cancelled"),
    ("dispatched", "running"),
    ("dispatched", "cancelled"),
    ("running", "blocked"),
    ("running", "completed"),
    ("running", "cancelled"),
    ("blocked", "running"),
    ("blocked", "cancelled"),
    ("completed", "in_review"),
    ("completed", "cancelled"),
    ("in_review", "accepted"),
    ("in_review", "rework"),
    ("in_review", "completed"),
    ("in_review", "cancelled"),
    ("rework", "ready"),
    ("rework", "cancelled"),
}


def transition(current: str, new: str) -> str:
    if (current, new) not in ALLOWED:
        raise ConductorError("illegal_transition", f"不允许的状态迁移: {current} -> {new}")
    return new
