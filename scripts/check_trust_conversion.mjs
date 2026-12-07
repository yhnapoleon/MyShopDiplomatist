// Exercise paid and abandoned ordinary quotes and the optional trust prompts in Edge.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {chromium} from 'playwright-core';

const [origin, serviceId] = process.argv.slice(2);
const browser = await chromium.launch({channel:'msedge'});
try {
  const context = await browser.newContext();
  const page = await context.newPage();
  const api = context.request;
  const errors = [];
  page.on('pageerror', error=>errors.push(error.message));
  async function post(path, data, client=api) {
    const res = await client.post(origin+path,{data});
    assert(res.ok(),path+' '+await res.text());
    return res.json();
  }
  async function get(path) {
    const res = await api.get(origin+path);
    assert(res.ok(),await res.text());
    return res.json();
  }
  async function rate(label, choice) {
    const card = page.locator('details.reply-feedback').filter({has:page.getByText('评价'+label,{exact:true})}).last();
    const summary = card.locator('summary');
    if(await card.getAttribute('open')===null)await summary.click();
    await card.getByRole('button',{name:choice,exact:true}).click();
    await card.getByRole('button',{name:choice,exact:true,pressed:true}).waitFor();
  }
  const goto = id=>page.goto(origin+'/?view=order&shop=electronics&c='+id);
  await post('/v1/demo/session',{merchant:'electronics',buyer:'buyer-a'});
  const shop = await get('/v1/store');
  const main = {product:'st122hd4ku',option:shop.products.st122hd4ku.default_option,quantity:1};
  const ids = [];
  for(const buy of [false,true]) {
    const {conversation_id:id} = await post('/v1/store/visits',{...main,client_event_id:randomUUID()});
    ids.push(id);
    await goto(id);
    const panel=page.locator('.order-panel');
    await panel.getByLabel('同单商品',{exact:true}).selectOption('hdmm3mp');
    await panel.getByRole('button',{name:'加入本单'}).click();
    const quotePath='/v1/store/visits/'+id+'/quote';
    const issued=page.waitForResponse(res=>res.url()===origin+quotePath);
    const viewed=page.waitForResponse(res=>res.url().endsWith('/'+id+'/observation') &&
      res.request().postDataJSON()?.stage==='quote' && res.ok());
    await panel.getByRole('button',{name:'核对同单价格与优惠'}).click();
    const response=await issued, quote=await response.json();
    assert.equal((await post(quotePath,response.request().postDataJSON())).quote_id,quote.quote_id);
    if(!buy) {
      const label=panel.getByText('评价这份报价',{exact:true});
      await label.scrollIntoViewIfNeeded();
      await viewed;
      continue;
    }
    await rate('这份报价','我信得过');
    await viewed;
    await rate('这份报价','还想再核实');
    const checkoutPath='/v1/store/visits/'+id+'/checkout';
    const payment=page.waitForResponse(res=>res.url()===origin+checkoutPath);
    await panel.getByRole('button',{name:/确认支付.*278/}).click();
    const paid=await payment, order=await paid.json();
    assert.equal((await post(checkoutPath,paid.request().postDataJSON())).order_ref,order.order_ref);
    await rate('这份付款明细','我信得过');
    await page.reload();
    await panel.getByText('评价这份付款明细',{exact:true}).click();
    await panel.getByRole('button',{name:'我信得过',pressed:true}).waitFor();
    const desk=(await browser.newContext()).request;
    await post('/v1/account/merchant/login',{username:'digital',password:'ZhidaDemo26'},desk);
    await post('/v1/merchant/store/orders/'+order.order_ref+'/fulfillment',{action:'ship'},desk);
    await page.reload();
    await panel.getByRole('button',{name:'查看各站停留与时效'}).click();
    await rate('这份物流判断','还想再核实');
  }
  const ordinary=await get('/v1/store/visits/'+ids[1]);
  const foreign=(await browser.newContext()).request;
  await post('/v1/demo/session',{merchant:'electronics',buyer:'buyer-b'},foreign);
  const path='/v1/store/visits/'+ids[1]+'/observation';
  assert.equal((await foreign.post(origin+path,{data:{stage:'payment',subject:ordinary.order_ref,choice:'trust'}})).status(),404);
  assert.equal((await api.post(origin+path,{data:{stage:'refund',subject:'unknown',choice:'trust'}})).status(),404);
  // The paid guided fixture has a real inspection case and a store order. Use both lines for distinct outcomes.
  const chat='/v1/conversations/'+serviceId;
  const service=await get('/v1/store/visits/'+serviceId);
  const clerk=(await browser.newContext()).request;
  await post('/v1/account/merchant/login',{username:'digital',password:'ZhidaDemo26'},clerk);
  const fulfill='/v1/merchant/store/orders/'+service.order_ref+'/fulfillment';
  let shipment=service;
  if(shipment.fulfillment==='unshipped')shipment=await post(fulfill,{action:'ship'},clerk);
  for(let i=0;i<12 && shipment.fulfillment!=='delivered';i++)shipment=await post(fulfill,{action:'deliver'},clerk);
  assert.equal(shipment.fulfillment,'delivered');
  const events=(await get(chat+'/messages')).events;
  const item=events.findLast(e=>e.return_inspection);
  await goto(serviceId);
  const clarification=events.find(e=>e.display_plan && !e.display_plan.quote);
  const message=page.locator('[data-event-seq="'+clarification.seq+'"]');
  await message.getByText('评价这条答复',{exact:true}).click();
  await message.getByRole('button',{name:'还想再核实'}).click();
  await message.getByRole('button',{name:/还想再核实/,pressed:true}).waitFor();
  const decision='/v1/store/inspections/'+serviceId+'/'+item.case_id+'/decision';
  await post(decision,{line:'1',intent:'different',condition:'complete',action:'preview'});
  const preview=(await get(chat+'/messages')).events.findLast(e=>e.refund_preview);
  await post(chat+'/actions',{action:'confirm_refund',case_id:preview.case_id,
    preview_id:preview.refund_preview.id,expected_version:preview.version,client_event_id:randomUUID()});
  await post(decision,{line:'2',intent:'different',condition:'complete',action:'handoff',note:'请核实线材用途。'});
  await goto(serviceId);
  await rate('这份退款回执','我信得过');
  await rate('这份工单记录','还想再核实');
  const {conversation_id:noSale}=await post('/v1/conversations',{client_event_id:randomUUID()});
  const discussion='/v1/conversations/'+noSale;
  await post(discussion+'/messages',{text:'柜台想装双屏',client_event_id:randomUUID()});
  const steps=async ()=>(await get(discussion+'/messages')).events.filter(e=>e.display_plan);
  const start=(await steps()).at(-1).display_plan;
  await post('/v1/store/display-plans/'+noSale+'/answers',{revision:start.revision,answers:{
    mode:'mirror',host:'dual',screen_a:'hdmi',screen_b:'hdmi',resolution:'fhd',
    band_a:'1 米以内',band_b:'2 至 2.5 米',wire_a:3,wire_b:5}});
  const advice=(await steps()).at(-1);
  assert.deepEqual(advice.display_plan.quote.items,[]);
  await page.goto(origin+'/?view=buyer&shop=electronics&c='+noSale);
  const answer=page.locator('[data-event-seq="'+advice.seq+'"]');
  await answer.getByText('评价这条答复',{exact:true}).click();
  await answer.getByRole('button',{name:'我信得过'}).click();
  await answer.getByRole('button',{name:/我信得过/,pressed:true}).waitFor();
  const singles=[];
  for(const pay of [false,true]){
    const {conversation_id:id}=await post('/v1/store/visits',{...main,client_event_id:randomUUID()});
    singles.push(id);
    const visible=page.waitForResponse(res=>res.url().endsWith('/'+id+'/observation') &&
      res.request().postDataJSON()?.stage==='item_price' && res.ok());
    await goto(id);
    await page.getByText('评价这款商品的标价',{exact:true}).scrollIntoViewIfNeeded();
    await visible;
    if(pay){
      await rate('这款商品的标价','我信得过');
      await page.getByRole('button',{name:/确认支付.*229/}).click();
      await page.locator('.order-summary').waitFor();
    }
  }
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({baskets:ids,noSale,singles}));
} finally {
  await browser.close();
}
