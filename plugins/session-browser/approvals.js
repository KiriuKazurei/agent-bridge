// Native approval observation: which sessions currently hold a pending
// approval, so the session snapshot can report `awaiting_approval` and the
// attempt state can list `pending_approval_ids`.
//
// This is observation only. The plugin never answers an approval, never calls
// a human decision interface, and never claims a decision it did not witness:
// an `approval/asked` event enters the set, the matching `approval/decided`
// event removes it.
export class ApprovalObserver {
  constructor({ ctx, logger }) {
    this.ctx = ctx;
    this.logger = logger;
    /** sessionId -> Map(askedId -> { id, call_id, tool_name, asked_at }) */
    this.pending = new Map();
    this.off = null;
  }

  apply() {
    this.off = this.ctx.on('session/event', (session, event) => {
      const sessionId = session?.id;
      if (typeof sessionId !== 'string') return;
      if (event?.type === 'approval/asked') {
        const bucket = this.pending.get(sessionId) ?? new Map();
        bucket.set(event.data.id, {
          id: event.data.id,
          call_id: event.data.callId ?? null,
          tool_name: event.data.toolName ?? null,
          asked_at: typeof event.time === 'number' ? event.time / 1000 : null,
        });
        this.pending.set(sessionId, bucket);
      } else if (event?.type === 'approval/decided') {
        const bucket = this.pending.get(sessionId);
        if (bucket) {
          bucket.delete(event.data.id);
          if (bucket.size === 0) this.pending.delete(sessionId);
        }
      }
    });
    return this.off;
  }

  pendingOf(sessionId) {
    const items = [...(this.pending.get(sessionId)?.values() ?? [])];
    return { ids: items.map(item => item.id), items };
  }

  dispose() {
    this.off?.();
    this.off = null;
    this.pending.clear();
  }
}
