import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';

export async function checkReceiptLoss({origin, cid, page, buyer, merchant, visit, post, mode}) {
  assert(['before', 'after'].includes(mode));
  const path = '/v1/conversations/' + cid + '/actions';
  let packet, committed, clicks = 0;
  const confirm = page.getByRole('button', {name:'确认申请', exact:true}).last();
  await page.route(origin + path, async route => {
    if (route.request().method() !== 'POST') return route.continue();
    packet = route.request().postDataJSON();
    assert.equal(packet.action, 'confirm_refund');
    clicks++;
    if (mode === 'after') {
      const res = await route.fetch({maxRetries:0});
      assert.equal(res.status(), 202);
      committed = await res.json();
    }
    await route.abort('connectionreset');
  });
  await confirm.click();
  const alert = page.getByRole('alert');
  await alert.waitFor();
  const notice = await alert.innerText();
  console.error(mode + ' / ' + notice);
  const read = async () => {
    const res = await buyer.request.get(origin + '/v1/store/visits/' + cid);
    assert(res.ok(), await res.text());
    return (await res.json()).refunds;
  };
  const initial = await read();
  assert.equal(initial.length, mode === 'after' ? 1 : 0);
  assert.match(notice, mode === 'after' ? /已核对.*已登记/ : /尚未查到.*可.*确认申请/);
  await page.unroute(origin + path);
  await page.reload();
  if (mode === 'before') {
    await confirm.waitFor();
    assert.equal(await confirm.isEnabled(), true);
    assert.equal((await read()).length, 0);
    const admission = page.waitForResponse(res => res.url() === origin + path && res.request().method() === 'POST');
    await confirm.click();
    const response = await admission;
    assert.equal(response.status(), 202);
    const retry = response.request().postDataJSON();
    assert.equal(retry.preview_id, packet.preview_id);
    packet = retry;
    committed = await response.json();
  }
  const op = committed.operation_id;
  assert.ok(op);
  const section = page.getByRole('region',{name:'当前售后申请'});
  await section.getByText('操作号 ' + op,{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'确认申请', exact:true, disabled:false}).count(), 0);
  const receipt = page.locator('.order-panel .order-receipt').filter({hasText:'71.31'});
  await receipt.waitFor();
  async function details() {
    const lookup = page.waitForResponse(res => res.url().endsWith('/tools/get_after_sale'));
    await section.getByRole('button',{name:'查询售后进度'}).click();
    const info = await (await lookup).json();
    assert.equal(info.operation_id, op);
    assert.equal(info.preview_id, packet.preview_id);
    assert.equal(info.amount_cents, 7131);
    return info;
  }
  const admitted = await details();
  await section.getByText('售后查询明细').click();
  await section.getByText(/资金状态：尚未开始退款/).waitFor();
  assert.equal(admitted.funds_status, 'not_started');
  for (const id of [packet.client_event_id, randomUUID()]) {
    const replay = await post(buyer,path,{...packet,client_event_id:id});
    assert.equal(replay.operation_id, op);
  }
  await page.waitForFunction(async (url) => (await (await fetch(url)).json()).refunds[0]?.after === 'under_review',
    '/v1/store/visits/' + cid, {timeout:30000});
  const merchantPath = '/v1/merchant/store/orders/' + visit.order_ref + '/refunds/' + op;
  await post(merchant,merchantPath,{action:'awaiting_return'});
  await post(buyer,'/v1/store/visits/' + cid + '/returns/' + op,{});
  for (const action of ['receive','approved','settle']) await post(merchant,merchantPath,{action});
  const settled = await details();
  assert.equal(settled.funds_status, 'completed');
  await section.getByText(/资金状态：已退款/).waitFor();
  const refunds = await read();
  assert.equal(refunds.length, 1);
  assert.equal(refunds[0].id, op);
  assert.equal(clicks, 1);
  return {mode, order:visit.order_ref, preview:packet.preview_id, operation:op, notice,
    refunds_before_refresh:initial.length, amount_cents:settled.amount_cents,
    funds_at_registration:admitted.funds_status, funds_after_settlement:settled.funds_status,
    payment_receipt:settled.receipts.find(row => row.source === 'simulated_payment')?.event_id,
    same_key_and_fresh_key_replay:true};
}
