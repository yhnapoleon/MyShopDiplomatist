"""Case-scoped, budgeted model input. Only the input is visible to the model."""
import json
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from uuid import UUID


def serialize_input(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _estimate(text):
    # Pending model selection, count short Latin chunks, punctuation and
    # whitespace, and allow two units per non-ASCII character.
    return sum((len(part) + 2) // 3 if part.isascii() else 2
               for part in re.findall(r"[a-zA-Z0-9]+|\s+|.", text))


def _pick(row, keys):
    result = {}
    for key in keys.split():
        value = row.get(key)
        if isinstance(value, (date, UUID)):
            value = str(value)
        if isinstance(value, (str, int, float, bool)):
            result[key] = value
    return result


def _authorized(row, scope):
    if (row.get("visibility", "buyer") not in ("buyer", "public")
            or row.get("authorized") is False or row.get("private")):
        return False
    # Unlabelled rows inherit their owned stream; explicit scope must agree.
    for metadata in (row, row.get("scope") or {}):
        if not isinstance(metadata, dict):
            return False
        for key in ("merchant", "buyer", "conversation_id"):
            if key in metadata and str(metadata[key]) != str(scope.get(key)):
                return False
    return True


def _instant(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        value = datetime.combine(value, datetime.min.time())
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


_EVIDENCE_FIELDS = {
    "shipment": "order_ref line label package status scanned_at quantity fulfillment link_status unassigned_quantity",
    "size_row": "style size sleeve_cm source",
    "policy": "text locator revision doc_revision clause as_of valid_from valid_until",
    "product": "text locator revision doc_revision sku as_of valid_from valid_until",
}
_SOURCE_FIELDS = "type seq start end quote ref tool receipt_id surface_ref opaque_ref surface_version"


def _shipment_packages(row, scope):
    packages = []
    for parcel in row["packages"]:
        if not _authorized(parcel, scope) or parcel.get("line") != row["line"]:
            continue
        item = _pick(parcel, "package quantity status scanned_at source")
        for key, fields in (("estimated_at", "arrival_at reported_at source"),
                            ("promised_at", "arrival_at reported_at source"),
                            ("delivery_scan", "scanned_at status source")):
            record = parcel.get(key)
            if record and _authorized(record, scope):
                item[key] = _pick(record, fields)
        packages.append(item)
    return packages


def _evidence_kind(row):
    if "scanned_at" in row or "package" in row:
        return "shipment"
    if row.get("segment_id"):
        return "product" if row.get("kind") in ("size", "wash", "compatibility", "product") else "policy"
    if row.get("kind") in ("product", "policy"):
        return row["kind"]
    if "sleeve_cm" in row and row.get("locator") and row.get("doc_revision"):
        return "product"
    if "sleeve_cm" in row:
        return "size_row"
    return row.get("kind") or row.get("source_kind")


def _invalid(row, kind, fresh, state, versions, revisions, as_of):
    if row.get("revoked") or row.get("valid") is False:
        return "invalidated"
    deps = row.get("depends_on", {})
    if not isinstance(deps, dict) or any(versions.get(field) != version or version is None
                                         for field, version in deps.items()):
        return "superseded_dependency"
    if kind == "shipment":
        if not fresh:
            return "needs_live_lookup"
        selected = state.get("selected") or {}
        if not all(selected.get(k) is not None and row.get(k) == selected[k] for k in ("order_ref", "line")):
            return "different_object"
    elif kind == "size_row":
        slot = state.get("sizes", {}).get(row.get("style"))
        if not slot or not row.get("size") or slot.get("value") != row["size"]:
            return "different_object"
        if not fresh and slot.get("version") and row.get("depends_on", {}).get(
                "sizes." + row["style"]) != slot["version"]:
            return "unverified_dependency"
    elif kind in ("policy", "product"):
        revision = row.get("doc_revision", row.get("revision"))
        locator = row.get("locator")
        authority_key = row.get("segment_id") or locator
        if (not isinstance(locator, str) or not locator or not isinstance(revision, (str, int))
                or revisions.get(authority_key) != revision):
            return "revision_unverified"
        start, end = row.get("valid_from"), row.get("valid_until")
        if start or end:
            if as_of is None:
                return "as_of_required"
            try:
                when = _instant(as_of)
                expired = (start and when < _instant(start)) or (end and when >= _instant(end))
            except (ValueError, TypeError):
                return "invalid_validity"
            if expired:
                return "outside_validity"
    else:
        return "unsupported_evidence"
    return None


def assemble_context(case, command, input_seq, history, *, budget=4096, output_reserve=512,
                     tool_reserve=256, protocol_reserve=64, count_tokens=None, counter_name=None,
                     current_evidence=(), revisions=None, as_of=None, required_refs=(), scope=None,
                     other_cases=None, recent_limit=64):
    """Build at input_seq from an authorized conversation/visible history.

    current_evidence contains trusted tool results for this turn. Policy or
    product excerpts additionally need revisions[locator], and business time
    as_of for [valid_from, valid_until). Missing required_refs block inference.
    count_tokens receives serialized, complete input. The default counter is
    a deterministic estimate. other_cases can supply case metadata for summaries.
    """
    if min(budget, output_reserve, tool_reserve, protocol_reserve, recent_limit) < 0:
        raise ValueError("Budget and reserves must be nonnegative")
    scope = _pick(scope if scope is not None else case, "merchant buyer conversation_id")
    if not _authorized(case, scope):
        raise PermissionError("Case outside the supplied conversation scope")
    measure = count_tokens or _estimate
    limit = max(0, budget - output_reserve - tool_reserve - protocol_reserve)
    included, omitted = [], []
    manifest = {"budget": budget, "input_limit": limit, "output_reserve": output_reserve,
                "tool_reserve": tool_reserve, "protocol_reserve": protocol_reserve,
                "counter": counter_name or ("injected" if count_tokens else "mixed-script-estimate-v1"),
                "included": included, "omitted": omitted}

    def record(entries, source, reason):
        entries.append({"source": source, "reason": reason})

    active = str(case["id"])
    state = case.get("state") or {}
    focus = _pick(case, "id kind goal owner phase version release_id knowledge_release_id config_version pending_question")
    focus["id"] = active
    payload = {"current": dict(_pick(command, "text action case_id surface_ref opaque_ref expected_version"),
                               seq=input_seq),
               "scope": scope, "case": focus, "evidence": [], "history": [], "other_cases": []}
    needed = [f"message:{input_seq}", f"case:{active}@{case.get('version', 0)}"]
    cutoff = 0
    superseded = state.get("superseded", ())
    for old in superseded:
        record(omitted, f"field:{old['field']}@{old['version']}", "superseded")
    versions = {}
    for style, slot in sorted(state.get("sizes", {}).items()):
        field = "sizes." + style
        # The revision adapter imports a populated M1 field as version one.
        version = slot.get("version", 1)
        versions[field] = version
        item = dict(_pick(slot, "value role replaces_version source_seq"), version=version)
        item["source"] = _pick(slot.get("source") or {}, _SOURCE_FIELDS)
        focus.setdefault("sizes", {})[style] = item
        needed.append(f"field:{field}@{version}")
        if slot.get("replaces_version") or any(old["field"] == field for old in superseded):
            cutoff = max(cutoff, slot.get("source_seq", 0))
    if state.get("selected"):
        focus["selected"] = _pick(state["selected"], "order_ref line")
        focus["selection_source"] = _pick(state.get("selection_source") or {}, _SOURCE_FIELDS)
        versions["selected"] = state.get("selected_version", 1)
        focus.update(_pick(state, "selection_replaces_version"))
        focus["selected_version"] = versions["selected"]
        needed.append(f"field:selected@{versions['selected']}")
        if (versions["selected"] or 0) > 1:
            cutoff = max(cutoff, focus["selection_source"].get("seq", 0))
    if state.get("query"):
        focus["query"] = _pick(state["query"], "order_ref color yesterday")
        for field in focus["query"]:
            slot = state.get("query_sources", {}).get(field)
            if not slot:
                continue
            field_ref = f"query.{field}"
            versions[field_ref] = slot["version"]
            source = _pick(slot["source"], _SOURCE_FIELDS)
            focus.setdefault("query_sources", {})[field] = dict(
                _pick(slot, "version replaces_version"), source=source)
            needed.append(f"field:{field_ref}@{slot['version']}")
            if slot.get("replaces_version"):
                cutoff = max(cutoff, source["seq"])
                record(omitted, f"field:{field_ref}@{slot['replaces_version']}", "superseded")
    if case.get("kind") == "knowledge":
        focus["knowledge"] = _pick(state.get("knowledge", {}), "topic sku order_ref line device cable region")
    if case.get("kind") == "refund":
        if state.get("draft"):
            focus["refund_request"] = _pick(state["draft"], "order_ref line quantity reason method")
        if state.get("refund_preview"):
            preview = state["refund_preview"]
            focus["refund_preview"] = _pick(preview, "id revision order_ref line quantity amount_cents currency method expires_at")
            needed.append(f"preview:{preview['id']}@{preview['revision']}")
        if state.get("operation_id"):
            focus["operation_id"] = state["operation_id"]
            needed.append("operation:" + state["operation_id"])
    if state.get("delivery_question"):
        question = state["delivery_question"]
        focus["delivery_question"] = dict(_pick(question, "topic"), source=_pick(question["source"], _SOURCE_FIELDS))
        needed.append(f"question:{question['source']['seq']}")
    if state.get("surface"):
        surface = state["surface"]
        if str(surface.get("case_id", active)) == active and surface.get("version") == case.get("version"):
            focus["surface"] = dict(_pick(surface, "ref version"),
                                    choices=[_pick(o, "ref order_ref line label") for o in surface["choices"]])
            needed.append("surface:" + str(surface.get("ref")))
        else:
            record(omitted, "surface:" + str(surface.get("ref")), "superseded")

    nearby, archived, candidates = [], defaultdict(list), []
    superseded_seqs = {old.get("source_seq") for old in superseded}
    for msg in sorted(history, key=lambda m: m["seq"]):
        seq = msg["seq"]
        ref = f"message:{seq}"
        msg_case = str(msg.get("case_id") or "")
        role = msg.get("role")
        if not _authorized(msg, scope) or role not in ("buyer", "agent", "staff", "human", "notice"):
            record(omitted, ref, "unauthorized")
        elif seq >= input_seq:
            record(omitted, ref, "current_input" if seq == input_seq else "after_input")
        elif not msg_case:
            record(omitted, ref, "unbound_case")
        elif msg.get("superseded") or msg.get("valid") is False:
            record(omitted, ref, "superseded")
        elif msg_case != active:
            archived[msg_case].append(msg)
        else:
            if role == "agent":
                for i, row in enumerate(msg.get("evidence") or ()):
                    candidates.append((row, "history", f"{ref}:evidence:{i}"))
            if seq in superseded_seqs or seq < cutoff:
                record(omitted, ref, "pre_correction")
                if focus.get("goal") == msg.get("text"):
                    focus["goal"] = {"fit": "比较款式尺码", "shipment": "查询所选商品物流"}.get(
                        case["kind"], case["kind"])
            elif role != "buyer":
                # Historical answers can repeat withdrawn policies/old scans
                # without structured evidence. Only valid evidence is reused.
                record(omitted, ref, "historical_reply")
            else:
                nearby.append({"role": "buyer", "seq": seq, "text": msg["text"]})

    evidence = {}
    last_scan = {}
    candidates.extend((r, "case", "size:" + style) for style, r in state.get("rows", {}).items())
    if state.get("shipment"):
        candidates.append((state["shipment"], "case", "shipment"))
    candidates.extend((r, "case", f"saved:{i}") for i, r in enumerate(state.get("evidence", ())))
    candidates.extend((r, "live", f"live:{input_seq}:{i}") for i, r in enumerate(current_evidence))
    withdrawn = {(r["locator"], r.get("doc_revision", r.get("revision"))) for r, origin, _ in candidates
                 if origin == "live" and r.get("revoked") and isinstance(r.get("locator"), str)
                 and isinstance(r.get("doc_revision", r.get("revision")), (str, int))
                 and _authorized(r, scope) and str(r.get("case_id", active)) == active}
    required_refs = set(required_refs)
    for row, origin, fallback in candidates:
        ref = str(row.get("id") or row.get("ref") or row.get("evidence_ref") or fallback)
        kind = _evidence_kind(row)
        if not _authorized(row, scope) or str(row.get("case_id", active)) != active:
            record(omitted, ref, "unauthorized")
            continue
        reason = _invalid(row, kind, origin == "live", state, versions, revisions or {}, as_of)
        if revisions is not None and kind == "size_row":
            reason = "revision_unverified"
        if row.get("segment_id") and origin != "live":
            # A historical answer can repeat a still-published segment for a
            # different question or order. Only use this turn's scoped lookup.
            reason = "needs_live_lookup"
        if kind in ("product", "policy") and not reason and (
                row["locator"], row.get("doc_revision", row.get("revision"))) in withdrawn:
            reason = "invalidated"
        if origin == "history" and kind == "size_row" and not row.get("depends_on"):
            reason = "unverified_dependency"
        if reason:
            record(omitted, ref, reason)
            continue
        if kind == "size_row":
            identity = (kind, row["style"])
        elif kind == "shipment":
            identity = (kind, row["order_ref"], row["line"])
            # More than one parcel receipt can arrive out of network order.
            try:
                scan = _instant(row["scanned_at"])
            except (KeyError, TypeError, ValueError):
                scan = None
            if identity in last_scan and (scan is None or scan < last_scan[identity]):
                record(omitted, ref, "older_scan")
                continue
            if scan is not None:
                last_scan[identity] = scan
        elif row.get("segment_id"):
            identity = (kind, row["segment_id"])
        else:
            identity = (kind, row["locator"], row.get("clause"))
        item = dict(_pick(row, _EVIDENCE_FIELDS[kind] + " source_seq"), ref=ref, kind=kind)
        if row.get("segment_id"):
            item.update(_pick(row, "segment_id title sku size sleeve_cm unit method style"))
            item["parents"] = [_pick(p, "text locator role") for p in row.get("parents", ())]
        if kind == "shipment" and "packages" in row:
            item["packages"] = _shipment_packages(row, scope)
        if identity in evidence:
            record(omitted, evidence[identity][0]["ref"], "replaced_evidence")
        mandatory = row.get("required", origin != "history" and not required_refs)
        evidence[identity] = (item, mandatory or ref in required_refs)
    payload["evidence"] = [item for item, required in evidence.values() if required]
    optional_evidence = [item for item, required in evidence.values() if not required]
    available = {item["ref"] for item in payload["evidence"]}
    needed.extend(item["ref"] for item in payload["evidence"])

    def units():
        return measure(serialize_input(payload))

    minimum = units()
    manifest["required_tokens"] = minimum
    missing = sorted(required_refs - available)
    if missing or minimum > limit:
        for ref in needed:
            record(omitted, ref, "withheld_incomplete_input")
        for ref in missing:
            record(omitted, ref, "required_evidence_unavailable")
        for item in optional_evidence:
            record(omitted, item["ref"], "withheld_incomplete_input")
        for event in nearby:
            record(omitted, f"message:{event['seq']}", "withheld_incomplete_input")
        for events in archived.values():
            for event in events:
                record(omitted, f"message:{event['seq']}", "withheld_incomplete_input")
        manifest["input_tokens"] = 0
        return {"status": "needs_evidence" if missing else "needs_split", "input": None, "manifest": manifest,
                "required_sources": missing or needed,
                "action": "refresh_required_evidence" if missing else "shorten_required_evidence_or_split_task"}
    for ref in needed:
        record(included, ref, "required")

    def offer(collection, item):
        items = payload[collection]
        index = 0 if collection == "history" else len(items)
        items.insert(index, item)
        if units() <= limit:
            return True
        items.pop(index)
        return False

    for item in optional_evidence:
        admitted = offer("evidence", item)
        record(included if admitted else omitted, item["ref"], "valid_evidence" if admitted else "budget")
    # Tokenization work for optional raw turns is bounded even when the
    # complete audit and summary coverage span thousands of old events.
    first_recent = max(0, len(nearby) - recent_limit)
    for msg in nearby[:first_recent]:
        record(omitted, f"message:{msg['seq']}", "history_window")
    for msg in reversed(nearby[first_recent:]):
        if offer("history", msg):
            record(included, f"message:{msg['seq']}", "recent_buyer_message")
        else:
            record(omitted, f"message:{msg['seq']}", "budget")
    snapshots = {str(c["id"]): c for c in other_cases or ()}
    for cid, events in sorted(archived.items(), key=lambda pair: -pair[1][-1]["seq"]):
        snap = snapshots.get(cid, {})
        if (other_cases is not None and cid not in snapshots) or not _authorized(snap, scope):
            for msg in events:
                record(omitted, f"message:{msg['seq']}", "unauthorized")
            continue
        source_refs = [f"message:{events[0]['seq']}"]
        if len(events) > 1:
            source_refs.append(f"message:{events[-1]['seq']}")
        # A concurrent turn on a different case may already have advanced its
        # view. Mutable fields must correspond to a version visible at input_seq.
        last_version = next((m["version"] for m in reversed(events) if "version" in m), None)
        snapshot_visible = last_version is not None and last_version == snap.get("version")
        keys = "kind goal pending_question phase version" if snapshot_visible else "kind"
        summary = dict(_pick(snap, keys), case_id=cid,
                       coverage={"first_seq": events[0]["seq"], "last_seq": events[-1]["seq"],
                                 "count": len(events)}, source_refs=source_refs)
        if "kind" not in summary:
            summary["kind"] = next((e["kind"] for e in reversed(events) if e.get("kind")), "unknown")
        if snapshot_visible and snap.get("state", {}).get("selected"):
            summary["selected"] = _pick(snap["state"]["selected"], "order_ref line")
        admitted = offer("other_cases", summary)
        for msg in events:
            record(included if admitted else omitted, f"message:{msg['seq']}",
                   "case_summary" if admitted else "budget")
    manifest["input_tokens"] = units()
    return {"status": "ready", "input": payload, "manifest": manifest}
