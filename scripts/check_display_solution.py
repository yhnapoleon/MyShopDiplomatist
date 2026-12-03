"""Check the wiring decisions and prices against a migrated shop and its stock rows."""

import os
import sys
from contextlib import nullcontext
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_module2 import stack
from service.display_solution import assess, buyer_summary


def check(cur):
    mirror = dict(
        mode="mirror",
        host="hdmi",
        screen_a="hdmi",
        screen_b="hdmi",
        resolution="fhd",
        power="socket",
        run_a=1,
        wire_a=1.5,
        run_b=3.5,
        wire_b=1,
    )

    def plan(**change):
        return assess(cur, "electronics", mirror | change)

    quote = plan()["quote"]
    assert [(x["sku"], x["qty"]) for x in quote["items"]] == [
        ("st122hd4ku", 1),
        ("hdmm5m", 1),
    ]
    assert (quote["subtotal"], quote["discount"], quote["paid"]) == (32800, 3000, 29800)
    assert plan(wire_b=5)["quote"]["paid"] == 22900
    shortlist=plan(run_b=2.4)["quote"]
    assert shortlist["paid"]==28800 and shortlist["upgrade"]["paid"]==27800
    promoted=plan(run_b=2.4,offer_choice="upgrade")["quote"]
    assert [x["unit_paid"] for x in promoted["items"]]==[[20669],[7131]]
    assert plan(run_b=1.8)["quote"]["items"][-1]["sku"]=="hdmm3m"
    assert plan(mode="extend")["blocked"]
    assert plan(screen_b="other")["blocked"]
    assert plan(run_b=6)["blocked"]
    assert plan(power="usb")["title"] == "USB 电源规格"
    assert plan(power="usb", usb_volts=5, usb_amps=1)["blocked"]
    assert plan(power="usb", usb_volts=9, usb_amps=2)["blocked"]
    assert "5 V" in plan(power="usb", usb_volts=5, usb_amps=2)["quote"]["connection"]
    assert "5 V" in plan(power="usb", usb_volts=5, usb_amps=3)["quote"]["connection"]
    direct = plan(host="dual", mode="extend", wire_b=5)
    assert direct["quote"]["paid"] == 0 and not direct["quote"]["items"]
    assert "无需加购" in buyer_summary(direct)
    assert plan(host="mst", mode="extend")["quote"]["items"][0]["sku"] == "usbc-msth2"
    assert "298 元" in buyer_summary(plan())
    print("通过：镜像和扩展、端口与供电、两路长度、旧线复用、优惠与无须购买。")


if __name__ == "__main__":
    dsn = os.getenv("SERVICE_DATABASE_URL")
    with nullcontext((None, dsn)) if dsn else stack() as (_, database):
        with psycopg.connect(database, row_factory=dict_row) as db, db.cursor() as cur:
            check(cur)
