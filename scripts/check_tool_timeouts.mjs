import assert from 'node:assert/strict';
import {createInterface} from 'node:readline';
import {chromium} from 'playwright-core';

const origin=process.argv[2], input=createInterface({input:process.stdin})[Symbol.asyncIterator]();
async function db(op,table) {
  process.stdout.write(JSON.stringify({op,table})+'\n');
  assert.equal((await input.next()).value,'ok');
}
const browser=await chromium.launch({channel:'msedge'});
try {
  const ctx=await browser.newContext({viewport:{width:1440,height:1080}});
  ctx.setDefaultTimeout(16000);
  const page=await ctx.newPage();
  const merchant=await browser.newContext();
  async function post(context,path,data) {
    const r=await context.request.post(origin+path,{data});assert(r.ok(),await r.text());return r.json();
  }
  const buyer=(path,data)=>post(ctx,path,data);
  await buyer('/v1/account/buyer/login',{username:'lin',password:'ZhidaDemo26'});
  await buyer('/v1/account/buyer/shop',{merchant:'electronics'});
  await post(merchant,'/v1/account/merchant/login',{username:'digital',password:'ZhidaDemo26'});
  const products=await (await ctx.request.get(origin+'/v1/store')).json();
  const product='st122hd4ku',selection={product,option:products.products[product].default_option,quantity:1};
  const cid=(await buyer('/v1/store/visits',{...selection,client_event_id:crypto.randomUUID()})).conversation_id;
  const base='/v1/store/visits/'+cid;
  const order=(await buyer(base+'/checkout',selection)).order_ref;
  const fulfil='/v1/merchant/store/orders/'+order+'/fulfillment';
  let shipped=await post(merchant,fulfil,{action:'ship'});
  for(let i=0;i<8&&shipped.fulfillment!=='delivered';i++)shipped=await post(merchant,fulfil,{action:'deliver'});
  assert.equal(shipped.fulfillment,'delivered');
  const parcel=shipped.package, result={cid,order,parcel,cases:[]};
  await page.goto(origin+'/?view=order&shop=electronics&c='+cid);
  const dialog=page.getByRole('dialog',{name:'包裹各站时效'});
  const card=page.locator('.return-inspection').last();
  const button=(parent,name)=>parent.getByRole('button',{name,exact:true});
  for(const tool of ['shipment','policy']){
    if(tool==='policy'){
      await page.getByRole('textbox',{name:'消息',exact:true}).fill('这个分配器我想退，能帮我查查退货条件吗？');
      await button(page,'发送').click();
      await card.getByText('核算退款与满减',{exact:true}).waitFor();
    }
    for(const fault of ['transient','persistent']){
      const table=tool==='shipment'?'parcel_journey':'knowledge_original';
      const target=tool==='shipment'?'/route?package='+parcel:'/checks/policy';
      const subject=tool==='shipment'?dialog:card;
      const requests=[], steps=[];
      const bodies=[];
      const start=performance.now();
      const listener=r=>{
        if(r.url().includes('/checks/'))steps.push(new URL(r.url()).pathname.split('/').at(-1));
        if(!r.url().endsWith(target))return;
        const row={path:r.url().slice(origin.length),body:r.request().postData(),status:r.status(),elapsed_ms:Math.round(performance.now()-start)};
        requests.push(row);
        if(!r.ok())bodies.push(r.json().then(v=>{row.detail=v.detail;}));
      };
      page.on('response',listener);
      await db(table);
      const row={tool,fault,requests};
      if(tool==='shipment'){
        await button(page,'查看各站停留与时效').click();
        await dialog.getByText('正在查询包裹各站扫描…').waitFor();
        row.path_heading=await dialog.locator('header b').innerText();
        row.last_known=await dialog.getByText(/订单页最近记录/).innerText();
      }else{
        await card.getByLabel('实物情况').selectOption(fault==='transient'?'damage':'complete');
        await card.getByText('正在查询签收与条款…').waitFor();
        row.line=await card.getByLabel('选择退货商品').inputValue();
      }
      await db('blocked',table);
      const retry=subject.getByText(/暂时没有返回，正在重查/);
      await retry.waitFor();row.retry=await retry.innerText();
      if(fault==='persistent'){
        const resume=button(subject,tool==='shipment'?'继续查询这个包裹':'继续核查');
        await resume.waitFor();
        row.paused=await subject.getByRole('status').innerText();
        if(tool==='policy'){
          row.retained=await card.locator('.inspection-path b').allTextContents();
          assert.deepEqual(row.retained,['定位订单商品','回看当时怎么选的']);
          assert.equal(await button(card,'核对这件商品的退款申请').count(),0);
          assert(await button(card,'请店员接着核对条款').isEnabled());
          if(process.env.POLICY_TIMEOUT_IMAGE){
            const status=card.getByRole('status');
            const clip=await status.evaluate(el=>{
              el.scrollIntoView({block:'end',behavior:'instant'});
              const panel=el.closest('.return-inspection').getBoundingClientRect();
              const log=el.closest('.log').getBoundingClientRect();
              const bottom=Math.min(log.bottom,el.getBoundingClientRect().bottom+8,innerHeight);
              const top=Math.max(log.top+2,panel.top,bottom-650,0);
              return {x:panel.left,y:top,width:Math.min(panel.width,innerWidth-panel.left),height:bottom-top};
            });
            await page.screenshot({clip,path:process.env.POLICY_TIMEOUT_IMAGE});
          }
        }
        await db('release');await resume.click();
      }else await db('release');
      if(tool==='shipment'){
        await dialog.locator('.route-card').waitFor();
        row.completed=await dialog.locator('.route-card').innerText();
        await button(dialog,'关闭线路详情').click();
      }else{
        await card.getByText('核算退款与满减',{exact:true}).waitFor();
        const policy=card.locator('li').filter({hasText:'核验签收、时限与商品状态'});
        await policy.locator('summary').click();
        row.completed=await policy.innerText();
        row.step_requests=steps;
      }
      await Promise.all(bodies);page.off('response',listener);
      await db('finished');
      result.cases.push(row);
    }
  }
  // Keep the policy document locked until the merchant can see the new ticket.
  await db('knowledge_original');
  await card.getByLabel('实物情况').selectOption('unknown');
  await card.getByText('正在查询签收与条款…').waitFor();
  await db('blocked','knowledge_original');
  const transfer=button(card,'请店员接着核对条款');
  await transfer.waitFor();
  const response=page.waitForResponse(r=>r.url().endsWith('/decision') && r.request().method()==='POST');
  await transfer.click();
  const decision=await response;assert(decision.ok(),await decision.text());
  const {ticket_ref:ref}=await decision.json();
  const duplicate=await buyer(new URL(decision.url()).pathname,decision.request().postDataJSON());
  await page.getByText(new RegExp('工单 '+ref+' 已登记')).first().waitFor();
  const ticket=await (await ctx.request.get(origin+'/v1/tickets/'+ref)).json();
  const desk=await (await merchant.request.get(origin+'/v1/desk/cases/'+ticket.case_id)).json();
  const evidence=desk.ticket.evidence;
  result.handoff={ref,replayed_ref:duplicate.ticket_ref,order:evidence.complaint_target.order_ref,line:evidence.complaint_target.line,
    verified_steps:evidence.return_checks.map(c=>c.step),pending:evidence.handoff.pending};
  await db('release');
  await db('finished');
  console.log(JSON.stringify({result}));
} finally {await browser.close();process.stdin.destroy();}
