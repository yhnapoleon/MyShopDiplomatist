// Open the ordinary order panel, pay a quoted basket and withdraw a return in the buyer UI.
import assert from 'node:assert/strict';
import {chromium} from 'playwright-core';

import {checkReceiptLoss} from './refund_receipt_loss.mjs';
const [origin, cid, lossMode] = process.argv.slice(2);
const browser = await chromium.launch({channel:'msedge'});
async function checkout() {
  const buyer = await browser.newContext(), page = await buyer.newPage();
  const errors = [];
  page.on('pageerror', e=>errors.push(e.message));
  async function post(ctx,path,data) {
    const res=await ctx.request.post(origin+path,{data});
    assert(res.ok(),path+' '+await res.text());return res.json();
  }
  await post(buyer,'/v1/account/buyer/login',{username:'lin',password:'ZhidaDemo26'});
  await post(buyer,'/v1/account/buyer/shop',{merchant:'electronics'});
  const url=origin+'/?view=order&shop=electronics&c='+cid;
  await page.goto(url);
  const panel=page.locator('.order-panel');
  await panel.getByLabel('同单商品',{exact:true}).selectOption('hdmm3mp');
  await panel.getByRole('button',{name:'加入本单'}).click();
  await panel.getByRole('button',{name:'核对同单价格与优惠'}).click();
  const receipt=panel.getByLabel('同单商品明细');
  assert.match(await receipt.innerText(),/满 300 减 30/);
  const payment=page.waitForRequest(r=>r.url().endsWith('/visits/'+cid+'/checkout') && r.method()==='POST');
  await panel.getByRole('button',{name:/确认支付.*278/}).click();
  const payload=(await payment).postDataJSON();
  await panel.locator('.order-summary').waitFor();
  const visit=await (await buyer.request.get(origin+'/v1/store/visits/'+cid)).json();
  assert.equal(visit.paid_cents,27800);
  assert.equal(visit.shopping_brief.solution,undefined);
  const checkoutPath='/v1/store/visits/'+cid+'/checkout';
  assert.equal((await post(buyer,checkoutPath,payload)).order_ref,visit.order_ref);
  const altered=await buyer.request.post(origin+checkoutPath,{data:{...payload,extras:[]}});
  assert.equal(altered.status(),409);
  const merchant=await browser.newContext();
  await post(merchant,'/v1/account/merchant/login',{username:'digital',password:'ZhidaDemo26'});
  const fulfill='/v1/merchant/store/orders/'+visit.order_ref+'/fulfillment';
  let delivery=await post(merchant,fulfill,{action:'ship'});
  for(let hop=0; hop<12 && delivery.fulfillment!=='delivered';hop++)
    delivery=await post(merchant,fulfill,{action:'deliver'});
  assert.equal(delivery.fulfillment,'delivered');
  await page.reload();
  async function say(text){
    await page.getByRole('textbox',{name:'消息',exact:true}).fill(text);
    await page.getByRole('button',{name:'发送',exact:true}).click();
  }
  await say('这根线买错了，想退。');
  const card=page.locator('.return-inspection').last();
  await card.waitFor({timeout:90000});
  assert.equal(await card.getByLabel('选择退货商品').inputValue(),'2');
  await card.getByLabel('实物情况').selectOption('complete');
  const policy=card.locator('li').filter({hasText:'核验签收、时限与商品状态'});
  await policy.getByText('可申请七日无理由，寄回后验收').waitFor();
  const settlement=card.locator('li').filter({hasText:'核算退款与满减'});
  await settlement.locator('summary').click();
  const terms=await settlement.innerText();
  for(const value of ['71.31','206.69','7.69','278.00','低于','保留其余商品的成交优惠'])assert(terms.includes(value),terms);
  await card.getByRole('button',{name:'核对这件商品的退款申请'}).click();
  await page.getByRole('button',{name:'取消预览',exact:true}).last().waitFor();
  if (lossMode) {
    const result = await checkReceiptLoss({origin,cid,page,buyer,merchant,visit,post,mode:lossMode});
    assert.deepEqual(errors, []);
    console.log(JSON.stringify(result));
    return;
  }
  await say('算了，这根线我留下，这份申请撤掉吧。');
  await page.waitForFunction(()=>document.body.innerText.includes('已撤销')||document.body.innerText.includes('已取消'),{},{timeout:90000});
  const events=(await (await buyer.request.get(origin+'/v1/conversations/'+cid+'/messages')).json()).events;
  assert.equal(errors.length,0,errors.join('\n'));
  console.log(JSON.stringify({order:visit.order_ref,quote:visit.shopping_brief.basket.items.map(x=>({sku:x.sku,paid:x.unit_paid,discount:x.allocated_discount})),
      settlement:terms,replies:events.filter(e=>e.author==='customer_llm').map(e=>({text:e.text,id:e.model_request_id}))}));
}
async function reviewCases(cases) {
  const desk=await browser.newContext(), buyer=await browser.newContext();
  const login=async(ctx,path,data)=>{
    const r=await ctx.request.post(origin+path,{data});assert(r.ok(),await r.text());
  };
  await login(desk,'/v1/account/merchant/login',{username:'digital-desk',password:'ZhidaDemo26'});
  await login(buyer,'/v1/account/buyer/login',{username:'lin',password:'ZhidaDemo26'});
  await login(buyer,'/v1/account/buyer/shop',{merchant:'electronics'});
  const clerk=await desk.newPage(), shop=await buyer.newPage();
  for(const item of cases) {
    await shop.goto(origin+'/?view=order&shop=electronics&c='+item.cid);
    const card=shop.locator('.return-inspection').last();
    const check=card.locator('li').filter({hasText:'回看当时怎么选的'});
    await check.locator('summary').click();
    await clerk.goto(origin+'/?view=desk&shop=electronics&case='+item.ticket_case);
    const detail=clerk.locator('article details').filter({has:clerk.locator('summary').filter({hasText:'回看当时怎么选的'})});
    await detail.locator('summary').click();
    for(const surface of [check,detail]) {
      const rendered=await surface.innerText();
      for(const quote of item.pre_purchase)assert(rendered.includes(quote),rendered);
    }
  }
}
try {
  if(cid==='--review'){
    let input='';
    for await(const data of process.stdin)input+=data;
    await reviewCases(JSON.parse(input));
  } else await checkout();
} finally {await browser.close();}
