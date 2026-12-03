"""Tenant-scoped, immutable knowledge revisions and release snapshots."""
import base64
import gzip
import hashlib
import json
import math
import struct
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from .db import transaction
from .knowledge_import import SCOPE, index_text, parse_document, table_excerpt

DEMO_AS_OF = "2026-11-30T12:00:00+08:00"
DEFAULT_START = "2026-01-01T00:00:00+08:00"
SEED = Path(__file__).with_name("knowledge_seed")


class ReleaseConflict(RuntimeError):
    pass


def _time(value):
    try:
        date = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        if date.utcoffset() is None:
            raise ValueError
        return date
    except (ValueError, TypeError) as exc:
        raise ValueError("时间必须包含时区") from exc


def _record(row):
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()}


def _require(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"缺少{label}")
    return value.strip()


def get_release(cur, merchant, *, lock=False):
    suffix = " FOR SHARE" if lock else ""
    cur.execute("SELECT release_id FROM knowledge_head WHERE merchant=%s" + suffix, (merchant,))
    row = cur.fetchone()
    return row["release_id"] if row else None


def _lock(cur, merchant):
    cur.execute("INSERT INTO knowledge_head(merchant) VALUES (%s) ON CONFLICT DO NOTHING", (merchant,))
    cur.execute("SELECT release_id FROM knowledge_head WHERE merchant=%s FOR UPDATE", (merchant,))
    return cur.fetchone()["release_id"]


@lru_cache(maxsize=1)
def _cached_vectors():
    filename = SEED / "vectors.json.gz"
    if not filename.exists():
        return {}
    with gzip.open(filename, "rt", encoding="utf-8") as source:
        return json.load(source)


def _vectors(segments):
    from .knowledge_rank import DIMENSION, INDEX_VERSION, encode

    cache = _cached_vectors()
    cache = cache.get("vectors", {}) if cache.get("index_version") == INDEX_VERSION else {}
    texts = [index_text(seg) for seg in segments]
    vectors, missing = {}, []
    for text in dict.fromkeys(texts):
        key = hashlib.sha256(text.encode()).hexdigest()
        if key in cache:
            vectors[text] = list(struct.unpack(f"<{DIMENSION}f", base64.b64decode(cache[key])))
        else:
            missing.append(text)
    if missing:
        vectors.update(zip(missing, encode(missing), strict=True))
    for vector in vectors.values():
        if len(vector) != DIMENSION or not math.isclose(sum(v*v for v in vector), 1., abs_tol=.005):
            raise ValueError("编码器返回的维度或单位向量校验失败")
    return [vectors[t] for t in texts]


def import_document(cur, merchant, document_key, filename, content, kind, *,
                    valid_from=DEFAULT_START, valid_until=None, metadata=None, title=None):
    from .knowledge_rank import INDEX_VERSION

    document_key = _require(document_key, "资料标识")
    filename = _require(filename, "原件名")
    if "/" in filename or "\\" in filename or not isinstance(content, bytes) or not content:
        raise ValueError("需要原文件名和非空原件")
    start = _time(valid_from)
    end = _time(valid_until) if valid_until else None
    if end and start >= end:
        raise ValueError("截止时间必须晚于生效时间")
    metadata = {} if metadata is None else metadata
    segments, issues = parse_document(content, filename, kind, metadata)
    vectors = ([[] for _ in segments] if issues else _vectors(segments))
    revision, digest = str(uuid4()), hashlib.sha256(content).hexdigest()
    cur.execute("""INSERT INTO knowledge_original VALUES(%s,%s,%s) ON CONFLICT DO NOTHING""",
                (merchant, digest, content))
    cur.execute("""INSERT INTO knowledge_document(merchant, revision, document_key, filename,
        title, kind, sha256, metadata, issues, index_version, valid_from, valid_until)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s)""",
                (merchant,revision,document_key,filename,title or Path(filename).stem,kind,
                 digest,json.dumps(metadata),json.dumps(issues),INDEX_VERSION,start,end))
    for pos, (seg, vec) in enumerate(zip(segments, vectors, strict=True)):
        fields = seg["fields"]
        cur.execute("""INSERT INTO knowledge_segment(merchant, segment_id, revision, position,
            text, locator, sku, size, device, activity, region, event, fields, parents, embedding)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::real[])""",
                    (merchant,str(uuid4()),revision,pos,seg["text"],seg["locator"],
                     *(fields.get(k) or None for k in SCOPE),json.dumps(fields),json.dumps(seg["parents"]),
                     list(vec)))
    return preview_document(cur, merchant, revision)


_DOC = """SELECT d.revision,d.document_key,d.filename,d.title,d.kind,d.sha256,d.metadata,d.issues,
    d.index_version,d.valid_from,d.valid_until,d.created_at,
    (x.revision IS NOT NULL) AS revoked, x.reason AS revoke_reason,
    CASE WHEN x.revision IS NOT NULL THEN 'revoked'
         WHEN EXISTS (SELECT FROM knowledge_member m JOIN knowledge_head h USING(merchant,release_id)
            WHERE m.merchant=d.merchant AND m.revision=d.revision) THEN 'released'
         WHEN EXISTS (SELECT FROM knowledge_member m
            WHERE m.merchant=d.merchant AND m.revision=d.revision) THEN 'archived'
         ELSE 'draft' END AS status
    FROM knowledge_document d LEFT JOIN knowledge_revocation x USING(merchant,revision)"""
_SEG = """s.segment_id,s.position,s.text,s.locator,s.sku,s.size,s.device,s.activity,s.region,s.event,
          s.fields,s.parents"""
_REF = """d.revision,d.document_key,d.filename,d.title,d.kind,d.sha256,d.valid_from,d.valid_until,d.index_version"""


def list_documents(cur, merchant):
    cur.execute(_DOC + " WHERE d.merchant=%s ORDER BY d.created_at DESC,d.revision", (merchant,))
    docs = [_record(r) for r in cur.fetchall()]
    cur.execute("""SELECT release_id,parent_id,approved_by,action,restored_from,created_at
        FROM knowledge_release WHERE merchant=%s ORDER BY created_at DESC""", (merchant,))
    releases = [_record(r) for r in cur.fetchall()]
    return dict(release_id=get_release(cur,merchant), documents=docs, releases=releases)


def preview_document(cur, merchant, revision):
    cur.execute(_DOC + " WHERE d.merchant=%s AND d.revision=%s", (merchant,revision))
    row = cur.fetchone()
    if not row:
        raise KeyError("找不到本店资料修订")
    result = _record(row)
    cur.execute("SELECT " + _SEG + """ FROM knowledge_segment s WHERE merchant=%s AND revision=%s
                                      ORDER BY position""", (merchant,revision))
    result["segments"] = [dict(s) for s in cur.fetchall()]
    cur.execute("""SELECT d.revision FROM knowledge_document d
        JOIN knowledge_member m USING(merchant,revision) JOIN knowledge_head h USING(merchant,release_id)
        WHERE d.merchant=%s AND d.document_key=%s AND d.valid_from<=%s AND d.revision<>%s
        ORDER BY d.valid_from DESC LIMIT 1""", (merchant,result["document_key"],result["valid_from"],revision))
    previous = cur.fetchone()
    result["previous_revision"] = previous["revision"] if previous else None
    before = {}
    if previous:
        cur.execute("SELECT " + _SEG + " FROM knowledge_segment s WHERE merchant=%s AND revision=%s",
                    (merchant,previous["revision"]))
        before = {r["locator"]: index_text(r) for r in cur.fetchall()}
    after = {r["locator"]: index_text(r) for r in result["segments"]}
    result["changes"] = dict(added=sorted(after.keys()-before.keys()),removed=sorted(before.keys()-after.keys()),
                             changed=sorted(k for k in before.keys() & after.keys() if before[k] != after[k]))
    return result


def _members(cur, merchant, release):
    if not release:
        return {}
    cur.execute("""SELECT d.document_key,d.valid_from,d.revision FROM knowledge_member m
        JOIN knowledge_document d USING(merchant,revision) WHERE m.merchant=%s AND m.release_id=%s""",
                (merchant,release))
    return {(r["document_key"],r["valid_from"]):r["revision"] for r in cur.fetchall()}


def _snapshot(cur, merchant, parent, actor, action, members, restored=None, *, sync=True):
    release = str(uuid4())
    cur.execute("""INSERT INTO knowledge_release(merchant,release_id,parent_id,approved_by,action,restored_from)
        VALUES(%s,%s,%s,%s,%s,%s)""", (merchant,release,parent,actor,action,restored))
    cur.execute("""INSERT INTO knowledge_member SELECT %s,%s,revision FROM unnest(%s::text[]) revision""",
                (merchant,release,list(members.values())))
    cur.execute("UPDATE knowledge_head SET release_id=%s WHERE merchant=%s", (release,merchant))
    if sync:
        from .merchant_releases import follow_knowledge
        follow_knowledge(cur, merchant, release, actor, action)
    return release


def publish(cur, merchant, revisions, expected_parent, approved_by, *, sync=True):
    from .knowledge_rank import INDEX_VERSION

    actor = _require(approved_by, "批准人")
    if not revisions or not isinstance(revisions, (list,tuple)) or len(set(revisions)) != len(revisions):
        raise ValueError("请选择互不重复的资料修订")
    parent = _lock(cur,merchant)
    if parent != expected_parent:
        raise ReleaseConflict("发布版本已更新，请刷新后重新审阅")
    members = _members(cur,merchant,parent)
    cur.execute("""SELECT d.revision,d.document_key,d.valid_from,d.issues,d.index_version,
        x.revision IS NOT NULL AS revoked FROM knowledge_document d
        LEFT JOIN knowledge_revocation x USING(merchant,revision) WHERE d.merchant=%s AND d.revision=ANY(%s)""",
                (merchant,list(revisions)))
    docs = cur.fetchall()
    if len(docs) != len(revisions):
        raise KeyError("找不到本店资料修订")
    positions = set()
    for doc in docs:
        if doc["issues"] or doc["revoked"] or doc["index_version"] != INDEX_VERSION:
            raise ValueError("待核字段、撤销状态或索引代次阻止发布")
        key = (doc["document_key"],doc["valid_from"])
        if key in positions:
            raise ValueError("同一资料在同一时点只能发布一个修订")
        members[key] = doc["revision"]
        positions.add(key)
    return _snapshot(cur,merchant,parent,actor,"publish",members,sync=sync)


def rollback(cur, merchant, target_release, expected_parent, approved_by, *, sync=True):
    actor = _require(approved_by, "批准人")
    parent = _lock(cur,merchant)
    if parent != expected_parent:
        raise ReleaseConflict("发布版本已更新，请刷新后重新审阅")
    cur.execute("SELECT FROM knowledge_release WHERE merchant=%s AND release_id=%s", (merchant,target_release))
    if cur.fetchone() is None:
        raise KeyError("找不到本店历史清单")
    members = _members(cur,merchant,target_release)
    return _snapshot(cur,merchant,parent,actor,"rollback",members,target_release,sync=sync)


def revoke(cur, merchant, revision, reason, actor):
    reason, actor = _require(reason, "撤销原因"), _require(actor, "操作人")
    parent = _lock(cur,merchant)
    cur.execute("SELECT FROM knowledge_document WHERE merchant=%s AND revision=%s", (merchant,revision))
    if cur.fetchone() is None:
        raise KeyError("找不到本店资料修订")
    cur.execute("""INSERT INTO knowledge_revocation(merchant,revision,reason,actor)
        VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (merchant,revision,reason,actor))
    if cur.rowcount and parent:
        _snapshot(cur,merchant,parent,actor,"revoke",_members(cur,merchant,parent))


# Resolve the winning revision first. Withdrawing that revision must not make an older
# overlapping source silently authoritative. Time windows are [start, end).
_ELIGIBLE = """WITH applicable AS (
    SELECT DISTINCT ON (d.document_key) d.*,m.release_id
    FROM knowledge_member m
    JOIN knowledge_document d USING(merchant,revision)
    WHERE m.merchant=%s AND m.release_id=%s AND d.valid_from<=%s AND (d.valid_until IS NULL OR %s<d.valid_until)
    ORDER BY d.document_key,d.valid_from DESC
)
"""
_SCOPE_FROM = """ FROM applicable d JOIN knowledge_segment s USING(merchant,revision)
    LEFT JOIN knowledge_revocation x USING(merchant,revision) WHERE x.revision IS NULL """


def activity_catalog(cur, merchant, as_of, *, sku=None, region=None, release=None):
    when = _time(as_of)
    cur.execute(_ELIGIBLE + "SELECT s.activity,s.sku,s.event,d.title,s.text" + _SCOPE_FROM + """
        AND d.kind='activity' AND s.activity IS NOT NULL
        AND (s.region IS NULL OR s.region=%s)
        AND (%s::text IS NULL OR s.sku IS NULL OR s.sku=%s)
        ORDER BY d.title,s.activity,s.sku,s.position""", (merchant,release or get_release(cur, merchant),when,when,region,sku,sku))
    return cur.fetchall()


def named_fit_products(cur, merchant, release, question):
    when = _time(DEMO_AS_OF)
    cur.execute(_ELIGIBLE + """SELECT DISTINCT s.fields->>'family' AS family,
                s.fields->>'style' AS style,s.sku""" + _SCOPE_FROM + """
                AND d.kind='size' AND s.fields->>'family'<>''
                AND strpos(%s,s.fields->>'family')>0 ORDER BY family,style,s.sku""",
                (merchant,release or get_release(cur,merchant),when,when,question))
    matches = cur.fetchall()
    if not matches:
        return None, "本版资料中未找到该系列，请核实商品系列名称。" if any(
            prefix in question for prefix in ("系列「","系列【")) else None
    mapping = {row["style"]:row["sku"] for row in matches}
    if (len({row["family"] for row in matches}) != 1 or set(mapping) != {"常规","联名"}
            or len(matches) != 2 or len(set(mapping.values())) != 2):
        return None, "请指定一个系列，本店需要分别有常规款和联名款的尺码表。"
    return mapping, None


def policy_events(cur, merchant, kind, *, sku=None, region=None, activity=None, release=None):
    # The published clause identifies the clock. Its validity window is evaluated
    # only after obtaining the corresponding order, delivery or application receipt.
    cur.execute("""SELECT DISTINCT s.event FROM knowledge_member m
        JOIN knowledge_document d USING(merchant,revision)
        JOIN knowledge_segment s USING(merchant,revision)
        LEFT JOIN knowledge_revocation x USING(merchant,revision)
        WHERE m.merchant=%s AND m.release_id=%s AND d.kind=%s AND x.revision IS NULL
          AND (s.sku IS NULL OR s.sku=%s) AND (s.region IS NULL OR s.region=%s)
          AND (s.activity IS NULL OR s.activity=%s)""", (merchant,release or get_release(cur, merchant),kind,sku,region,activity))
    return {row["event"] for row in cur.fetchall()}


def eligible_segments(cur, merchant, as_of, *, kind=None, sku=None, size=None, device=None,
                      activity=None, region=None, event=None, release=None):
    when = _time(as_of)
    query = _ELIGIBLE + "SELECT " + _SEG + "," + _REF + ",d.release_id,s.embedding" + _SCOPE_FROM
    params = [merchant,release or get_release(cur, merchant),when,when]
    if kind:
        query += " AND d.kind=%s"
        params.append(kind)
    for key, value in (("sku",sku),("activity",activity),("region",region),("event",event)):
        query += f" AND (s.{key} IS NULL OR s.{key}=%s)"
        params.append(value)
    for key, value in (("size",size),("device",device)):
        if value:
            query += f" AND lower(s.{key})=lower(%s)"
            params.append(value)
    cur.execute(query + " ORDER BY d.document_key,s.position", params)
    return [dict(_record(row), index_text=index_text(row)) for row in cur.fetchall()]


def validate_segments(cur, merchant, as_of, segment_ids, *, release=None):
    head = get_release(cur,merchant,lock=True)
    wanted = set(segment_ids)
    if not wanted:
        return True
    when = _time(as_of)
    cur.execute(_ELIGIBLE + "SELECT s.segment_id" + _SCOPE_FROM + " AND s.segment_id=ANY(%s)",
                (merchant,release or head,when,when,list(wanted)))
    return wanted == {r["segment_id"] for r in cur.fetchall()}


def open_segment(cur, merchant, segment_id):
    cur.execute("SELECT " + _SEG + "," + _REF + """,x.revision IS NOT NULL AS revoked,x.reason AS revoke_reason,
        CASE WHEN x.revision IS NOT NULL THEN 'revoked'
             WHEN EXISTS (SELECT FROM knowledge_member m JOIN knowledge_head h USING(merchant,release_id)
                 WHERE m.merchant=d.merchant AND m.revision=d.revision) THEN 'released'
             ELSE 'archived' END AS status FROM knowledge_document d
        JOIN knowledge_segment s USING(merchant,revision) LEFT JOIN knowledge_revocation x USING(merchant,revision)
        WHERE s.merchant=%s AND s.segment_id=%s AND EXISTS (
            SELECT FROM knowledge_member m WHERE m.merchant=d.merchant AND m.revision=d.revision)""",
                (merchant,segment_id))
    row = cur.fetchone()
    return dict(_record(row), table_excerpt=table_excerpt(row)) if row else None


def original_file(cur, merchant, revision):
    cur.execute("""SELECT d.filename,o.content,d.sha256 FROM knowledge_document d
        JOIN knowledge_original o USING(merchant,sha256) WHERE d.merchant=%s AND d.revision=%s""",
                (merchant,revision))
    row = cur.fetchone()
    if row is None:
        raise KeyError("找不到本店原件")
    return row["filename"], bytes(row["content"]), row["sha256"]


def initialize_knowledge():
    with transaction() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('knowledge-seed-schema-v1'))")
        from . import merchant_releases
        # Existing knowledge-only databases also acquire the merchant manifest on startup.
        cur.execute("SELECT to_regclass('knowledge_bootstrap') AS tbl")
        if cur.fetchone()["tbl"]:
            cur.execute("SELECT FROM knowledge_bootstrap WHERE name='two-shops-v1'")
            if cur.fetchone() is not None:
                cur.execute(Path(__file__).with_name("merchant_releases.sql").read_text(encoding="utf-8"))
                merchant_releases.initialize(cur)
                return
        cur.execute(Path(__file__).with_name("knowledge.sql").read_text(encoding="utf-8"))
        cur.execute(Path(__file__).with_name("merchant_releases.sql").read_text(encoding="utf-8"))
        for release in json.loads((SEED / "catalog.json").read_text(encoding="utf-8")):
            merchant = release["merchant"]
            changed = []
            for source in release["documents"]:
                args = dict(source)
                path = SEED / args.pop("file")
                preview = import_document(cur,merchant,content=path.read_bytes(),**args)
                changed.append(preview["revision"])
            publish(cur,merchant,changed,get_release(cur,merchant),"演示资料运营")
        cur.execute("INSERT INTO knowledge_bootstrap VALUES ('two-shops-v1')")
        merchant_releases.initialize(cur)
