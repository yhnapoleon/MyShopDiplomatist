"""Versioned service cases and their SQL read model share one PostgreSQL transaction."""

import os
from uuid import UUID

from eventsourcing.application import Application, project_aggregate
from eventsourcing.domain import Aggregate, Snapshot, event
from eventsourcing.postgres import PostgresApplicationRecorder
from eventsourcing.persistence import StoredEvent
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb


class ServiceCase(Aggregate):
    @event("Opened")
    def __init__(self, cid, kind, goal, release, state, seq, offset, pending=None):
        self.cid = cid
        self.kind = kind
        self.goal = goal
        self.release = release
        self.state = state
        self.created_seq = seq
        self.offset = offset
        self.phase = "waiting_user" if pending else "open"
        self.owner = "bot"
        self.pending = pending

    @property
    def revision(self):
        return self.version + self.offset

    @event("InputAccepted")
    def accept(self, state, input_seq):
        self.state = state
        self.last_input_seq = input_seq
        if self.phase == "resolved":
            self.phase = "open"

    @event("PendingQuestionChanged")
    def set_question(self, pending):
        self.pending = pending

    @event("AnswerRecorded")
    def answer(self, state, pending, input_seq):
        self.state = state
        self.pending = pending
        self.phase = "waiting_user" if pending else "open"
        self.last_answered_input = input_seq

    @event("RefundPreviewWithdrawn")
    def withdraw_refund(self):
        self.state = dict(self.state)
        self.state.pop("refund_preview", None)
        self.state.pop("shown_preview", None)
        self.state.pop("refund_choices", None)
        self.pending = None

    @event("ResponsibilityChanged")
    def transition(self, owner, phase, reason):
        self.owner = owner
        self.phase = phase
        self.last_change = reason


class CaseRecorder(PostgresApplicationRecorder):
    def append_in_transaction(self, cursor, events):
        # Version 9.5.6's PostgreSQL writer retains version uniqueness, locking and notifications.
        # Use the caller's transaction so the cursor, projection and receipt commit together.
        self._insert_stored_events(cursor, events)


class CaseStore(Application):
    is_snapshotting_enabled = True

    def __init__(self):
        params = conninfo_to_dict(os.environ["SERVICE_DATABASE_URL"])
        config = {
            f"POSTGRES_{k.upper()}": v
            for k, v in params.items()
            if k in ("dbname", "host", "port", "user", "password")
        }
        super().__init__(
            {
                **config,
                "PERSISTENCE_MODULE": "eventsourcing.postgres",
                "APPLICATION_RECORDER_TOPIC": "service.case_store:CaseRecorder",
                "POSTGRES_ENABLE_DB_FUNCTIONS": "n",
                "POSTGRES_POOL_SIZE": "12",
            }
        )

    def write(self):
        return self.recorder.datastore.transaction(commit=True)

    def persist(self, cur, case, *, focus_seq=None, snapshot=False):
        events = [self.mapper.to_stored_event(e) for e in case.collect_events()]
        self.recorder.append_in_transaction(cur, events)
        cur.execute(
            """INSERT INTO case_view(id,conversation_id,kind,version,goal,phase,owner,
                      pending_question,release_id,state,created_seq,last_focus_seq)
                 VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                 ON CONFLICT(id) DO UPDATE SET version=excluded.version,phase=excluded.phase,
                      owner=excluded.owner,pending_question=excluded.pending_question,state=excluded.state,
                      last_focus_seq=COALESCE(%s,case_view.last_focus_seq)""",
            (
                case.id,
                case.cid,
                case.kind,
                case.revision,
                case.goal,
                case.phase,
                case.owner,
                case.pending,
                case.release,
                Jsonb(case.state),
                case.created_seq,
                focus_seq if focus_seq is not None else case.created_seq,
                focus_seq,
            ),
        )
        if snapshot or (case.version - len(events)) // 8 < case.version // 8:
            stored = self.snapshots.mapper.to_stored_event(Snapshot.take(case))
            self.snapshots.recorder._insert_stored_events(cur, [stored])

    def migrate(self):
        from pathlib import Path

        # Leave the original M1 table intact for comparing migrated UUIDs and state.
        with self.write() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(76003101)")
            cur.execute(Path(__file__).with_name("module1.sql").read_text("utf-8"))
            from .refund_worker import init_queue
            for filename in ("refund_ledger.sql", "gateway.sql", "tickets.sql", "advisor.sql"):
                cur.execute(Path(__file__).with_name(filename).read_text("utf-8"))
            cur.execute("ALTER TABLE turn ADD COLUMN IF NOT EXISTS business_receipt jsonb")
            init_queue(cur)
            cur.execute(Path(__file__).with_name("buyer_care.sql").read_text("utf-8"))
            from .advisor_catalog import PRODUCTS
            cur.executemany(
                "INSERT INTO sale_stock (merchant,sku,option,available,dispatch_days) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                [(p["shop"], sku, opt, 24, p["dispatch_days"])
                 for sku, p in PRODUCTS.items() for opt in p["options"]]
            )
            cur.execute(
                "SELECT 1 FROM dialogue_migration WHERE name='case-instances-v1'"
            )
            if cur.fetchone():
                return
            cur.execute("""SELECT s.*,c.merchant,c.seq,c.focus,
                (SELECT min(e.seq) FROM conversation_event e WHERE e.conversation_id=c.id
                 AND e.payload->>'case_id'=s.id::text) AS first_seen,
                (SELECT max(e.seq) FROM conversation_event e WHERE e.conversation_id=c.id
                 AND e.payload->>'case_id'=s.id::text) AS last_seen
                FROM service_case s JOIN conversation c ON c.id=s.conversation_id""")
            for row in cur.fetchall():
                state = row["state"]
                pending = "请选择要查询的订单商品" if state.get("surface") else None
                case = ServiceCase._create(
                    ServiceCase.Opened,
                    id=row["id"],
                    cid=str(row["conversation_id"]),
                    kind=row["kind"],
                    goal=goal_for(row["kind"]),
                    release=row["merchant"] + "-initial",
                    state=state,
                    seq=row["first_seen"] or 0,
                    offset=row["version"] - 1,
                    pending=pending,
                )
                self.persist(cur, case, focus_seq=row["last_seen"] or 0, snapshot=True)
                if row["focus"] == row["kind"]:
                    cur.execute(
                        "UPDATE conversation SET active_case_id=%s WHERE id=%s",
                        (case.id, case.cid),
                    )
            cur.execute("INSERT INTO dialogue_migration VALUES ('case-instances-v1')")


def goal_for(kind):
    return {
        "fit": "比较商品尺码",
        "shipment": "查询商品物流",
        "refund": "咨询售后退款",
        "complaint": "处理投诉与人工接待",
        "knowledge": "查阅商品资料与适用条款",
    }.get(kind, "客服咨询")


def instances(cur, cid):
    cur.execute(
        """SELECT v.*, r.edition AS release_edition FROM case_view v JOIN conversation c ON c.id=v.conversation_id
           LEFT JOIN merchant_release r ON r.release_id=v.release_id AND r.merchant=c.merchant
           WHERE v.conversation_id=%s ORDER BY v.last_focus_seq DESC,v.created_seq,v.id""",
        (str(cid),),
    )
    return [
        dict(row, id=str(row["id"]), conversation_id=str(row["conversation_id"]))
        for row in cur.fetchall()
    ]


def load_case(store, cur, case_id):
    # Read on the transaction that owns the conversation lock. Borrowing another
    # pooled connection here can starve a full pool of writers waiting for that lock.
    key = UUID(str(case_id))
    cur.execute(
        store.snapshots.recorder.select_events_statement
        + sql.SQL(" ORDER BY originator_version DESC LIMIT 1"),
        (key,),
    )
    checkpoint = cur.fetchone()
    previous = 0
    events = []

    def stored(row):
        return StoredEvent(
            row["originator_id"],
            row["originator_version"],
            row["topic"],
            bytes(row["state"]),
        )

    if checkpoint:
        previous = checkpoint["originator_version"]
        events.append(store.snapshots.mapper.to_domain_event(stored(checkpoint)))
    cur.execute(
        store.recorder.select_events_statement
        + sql.SQL(" AND originator_version>%s ORDER BY originator_version"),
        (key, previous),
    )
    events.extend(store.mapper.to_domain_event(stored(row)) for row in cur.fetchall())
    case = project_aggregate(None, events)
    if case is None:
        raise RuntimeError(f"Missing event stream for projected case {key}")
    return case
