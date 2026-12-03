"""Run against the local M1 demo. Opens fresh simulated conversations."""
import json
import os
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, build_opener, Request
from uuid import uuid4

ORIGIN = os.getenv("SERVICE_ORIGIN", "http://127.0.0.1:8768")


def request(client, path, data=None, status=200, headers=None, *, timeout=8):
    req = Request(ORIGIN + path, data=None if data is None else json.dumps(data).encode(),
                  headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with client.open(req, timeout=timeout) as res:
            assert res.status == status, (path, res.status)
            return json.load(res)
    except HTTPError as err:
        assert err.code == status, (path, err.code, err.read())
        return json.load(err)


def buyer(merchant, name):
    client = build_opener(HTTPCookieProcessor())
    request(client, "/v1/demo/session", {"merchant": merchant, "buyer": name})
    return client


if __name__ == "__main__":
    a = buyer("apparel", "buyer-a")
    create = {"client_event_id": str(uuid4())}
    conv = request(a, "/v1/conversations", create, 201)
    assert request(a, "/v1/conversations", create, 201) == conv
    path = "/v1/conversations/" + conv["conversation_id"]

    def say(text):
        return request(a, path + "/messages", {"text": text, "client_event_id": str(uuid4())}, 202)

    say("比较常规款 M 和联名款 M 的袖长")
    first = request(a, path + "/current")["cases"]["fit"]["state"]
    assert [first["rows"][k]["sleeve_cm"] for k in ("常规", "联名")] == [58, 60]
    say("昨天那件蓝色的发没发")
    before = request(a, path + "/current")["cases"]["shipment"]
    surface = before["state"]["surface"]
    assert [o["order_ref"] for o in surface["choices"]] == ["A-1001", "A-1002"]
    select = {"action": "select_line", "expected_version": before["version"], "surface_ref": surface["ref"],
              "opaque_ref": surface["choices"][1]["ref"], "client_event_id": str(uuid4())}
    receipt = request(a, path + "/actions", select, 202)
    assert request(a, path + "/actions", select, 202) == receipt
    request(a, path + "/actions", dict(select, opaque_ref=surface["choices"][0]["ref"]), 409)
    request(a, path + "/actions", dict(select, client_event_id=str(uuid4())), 409)
    snap = request(a, path + "/current")
    assert (snap["shipment"]["line"], snap["shipment"]["package"]) == ("2", "P-201")
    say("回到选码，联名款改 L")
    final = request(a, path + "/current")
    fit = final["cases"]["fit"]["state"]
    assert fit["rows"]["常规"] == first["rows"]["常规"] and fit["sizes"]["常规"] == first["sizes"]["常规"]
    assert (fit["sizes"]["联名"]["source_seq"], fit["rows"]["联名"]["sleeve_cm"]) == (7, 63)
    assert final["focus"] == "fit" and final["seq"] == 8 and final["shipment"] == snap["shipment"]
    # The reconnect header resumes after committed seq 6 and returns both remaining events.
    with a.open(Request(ORIGIN + path + "/events", headers={"Last-Event-ID": "6"}), timeout=8) as s:
        for seq in (7, 8):
            assert s.readline().decode().strip() == f"id: {seq}"
            assert json.loads(s.readline().decode()[6:])["seq"] == seq
            assert not s.readline().strip()
    for other in (buyer("apparel", "buyer-b"), buyer("electronics", "buyer-a")):
        for endpoint in ("/current", "/messages", "/events"):
            request(other, path + endpoint, status=404)
        request(other, path + "/actions", select, 404)
    print("PASS · M1 buyer journey, evidence, parcel binding, action replay, stale choice, SSE resume, buyer and merchant isolation.")
    print("conversation_id =", conv["conversation_id"])

