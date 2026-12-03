import assert from 'node:assert/strict';
import {readFile,writeFile,mkdir} from 'node:fs/promises';
import {chromium} from 'playwright-core';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';

if(!process.argv[2]){
 const scenes=['consult','compare','track','arrive','station','return','receipt','dispute','followup'];
 for(const phase of scenes){
   const result=spawnSync(process.execPath,[fileURLToPath(import.meta.url),phase],{stdio:'inherit'});
   if(result.status!==0)process.exit(result.status??1);
 }
 process.exit(0);
}
const base=process.env.JOURNEY_WORK||'.local/journey', origin=process.env.DISPLAY_DEMO_ORIGIN||(await readFile(base+'/origin','utf8')).trim();
const scene=process.argv[2],dir=base+'/'+(process.env.JOURNEY_CHECK?'check-':'')+scene+'-'+Date.now();
await mkdir(dir,{recursive:true});
const browser=await chromium.launch({channel:'msedge'});
const viewport={width:1600,height:900};
const ctx=await browser.newContext({viewport,...(process.env.JOURNEY_CHECK?{}:{recordVideo:{dir,size:viewport}}),locale:'zh-CN'});
await ctx.addInitScript(()=>{function install(){
 if(document.querySelector('#film-pointer')||!document.body)return;
 const pointer=document.createElement('div');pointer.id='film-pointer';pointer.innerHTML='<svg width="26" height="32" viewBox="0 0 26 32"><path d="M3 2 L21 17 L12 18 L16 28 L12 30 L8 20 L3 24 Z" fill="white" stroke="#17221e" stroke-width="1.8" stroke-linejoin="round"/></svg>';
 Object.assign(pointer.style,{position:'fixed',zIndex:2147483647,pointerEvents:'none',left:'-50px',top:'-50px',filter:'drop-shadow(0 1px 2px #45544a88)'});
 document.body.append(pointer);
 document.addEventListener('mousemove',e=>{const host=document.querySelector('dialog[open]')||document.body;if(pointer.parentElement!==host)host.append(pointer);pointer.style.left=e.clientX-3+'px';pointer.style.top=e.clientY-2+'px'},true);
 document.addEventListener('mousedown',()=>{pointer.animate([{transform:'scale(0.8)'},{transform:'scale(1)'}],{duration:240})},true);
 }addEventListener('DOMContentLoaded',install);install()});
const page=await ctx.newPage(),start=performance.now(),times={}, waits=[],facts=[], errors=[];
const now=()=>(performance.now()-start)/1000, hold=ms=>page.waitForTimeout(process.env.JOURNEY_CHECK?Math.min(ms,70):ms);
page.setDefaultTimeout(20000);page.on('pageerror',e=>errors.push(String(e)));
function mark(k){times[k]=now(); console.log(scene,k,times[k].toFixed(1))}
const btn=n=>page.getByRole('button',{name:n,exact:true});
const nav=n=>page.locator('nav').getByRole('link',{name:n,exact:true});
const cid=()=>new URL(page.url()).searchParams.get('c');
const get=async path=>{const res=await ctx.request.get(origin+path);assert(res.ok(),path+res.status());return res.json()};
const post=async(path,data)=>{const res=await ctx.request.post(origin+path,{data});assert(res.ok(),path+res.status());return res.json()};
let prev=[750,480];
async function focus(el,block='center'){await el.first().evaluate((e,b)=>e.scrollIntoView({block:b,behavior:'smooth'}),block);await hold(650)}
async function point(el){
 const o=el.first();await o.waitFor();let r=await o.boundingBox();if(!r||r.y<50||r.y+r.height>885){await focus(o);r=await o.boundingBox()}
 const [x,y]=[r.x+Math.min(r.width*.5,200),r.y+Math.min(r.height*.5,40)];
 await page.mouse.move(prev[0],prev[1]);for(let i=process.env.JOURNEY_CHECK?14:1;i<=14;i++){const f=i/14,k=f*f*(3-2*f);await page.mouse.move(prev[0]+(x-prev[0])*k,prev[1]+(y-prev[1])*k);await hold(17)}prev=[x,y];await hold(200);
}
async function click(el){await point(el);await el.first().click();await hold(400)}
async function type(el,t){await click(el);for(const c of t.match(/.{1,2}/gu)){await page.keyboard.insertText(c);await hold(68)}await hold(1100)}
async function until(fn,limit=140000){let finish=Date.now()+limit;while(Date.now()<finish){const result=await fn();if(result)return result;await hold(400)}throw new Error('等待业务结果超时')}
async function ask(k,t){
 const recent=cid()?(await get('/v1/conversations/'+cid()+'/messages')).events.at(-1)?.seq||0:0;
 mark(k);await type(page.getByRole('textbox',{name:'消息',exact:true}),t);await click(btn('发送'));
 const t0=now();const r=await until(async()=>cid()&&(await get('/v1/conversations/'+cid()+'/messages')).events.find(e=>e.seq>recent&&e.author==='customer_llm'&&e.model_request_id));
 const msg=page.locator('[data-event-seq="'+r.seq+'"]');await msg.waitFor();waits.push([t0,now()]);
 facts.push({input:t,cid:cid(),seq:r.seq,text:r.text,request:r.model_request_id,model:r.model,candidates:r.finder?.candidates?.map(p=>p.sku),ticket:r.ticket_ref,preview:r.refund_preview?.id});
 console.log(scene,'ANSWER',r.text.slice(0,190));return {r,msg};
}
async function readAnswer(msg,ms=4200){const answer=msg.locator('.shop-answer').first();await answer.waitFor();await focus(answer,'start');await point(answer.locator('p,table').first());await hold(ms);const last=answer.locator('p,table,ul').last();if(await last.count()){await focus(last);await hold(1500)}}
async function orderList(ref){await click(nav('我的订单'));const link=page.locator('.record-row').filter({hasText:ref});await focus(link);await hold(1300);await click(link);await page.getByRole('textbox',{name:'消息'}).waitFor()}
async function home(shop){await page.goto(origin+'/?view=home&shop='+shop);await page.locator('.photo-card').first().waitFor()}
async function waitCard(c){await c.waitFor();await focus(c);await hold(4500)}
const stateFile=base+(process.env.JOURNEY_CHECK?'/test-transaction.json':'/transaction.json');
let state={};try{state=JSON.parse(await readFile(stateFile,'utf8'))}catch{}
const save=()=>writeFile(stateFile,JSON.stringify(state,null,2));
const buyerLogin=async()=>{await post('/v1/account/buyer/login',{username:'lin',password:'ZhidaDemo26'});await post('/v1/account/buyer/shop',{merchant:'electronics'})};
const viewOrder=async()=>{await buyerLogin();await page.goto(origin+'/?view=order&shop=electronics&c='+state.cid);await page.locator('.order-panel').waitFor()};
const detail=()=>get('/v1/store/visits/'+state.cid);
const merchantLogin=async(user)=>post('/v1/account/merchant/login',{username:user,password:'ZhidaDemo26'});
async function operator(){await merchantLogin('digital');await page.goto(origin+'/?view=merchant&shop=electronics');await click(page.getByRole('link',{name:'订单与售后',exact:true}));await click(page.locator('.ops-list button').filter({hasText:state.order}));await page.locator('.ops-detail').waitFor()}
async function ensureOpen(el){const summary=el.locator('xpath=ancestor::details[not(@open)][last()]/summary');while(await summary.count())await click(summary.first())}
async function readVisible(a){
 if(await a.msg.locator('.shop-answer:visible').count())await readAnswer(a.msg);
 const money=a.msg.locator('.money-sheet:visible');if(await money.count()){await focus(money.last());await hold(3500)}
 if(!(await a.msg.locator('.shop-answer:visible,.money-sheet:visible').count())){await focus(a.msg,'start');await hold(3000)}
}
const card=()=>page.locator('.display-plan').last();
async function selectAnswer(f,label){
 const g=card().getByRole('group',{name:f,exact:true});await focus(g);await click(g.getByRole('button',{name:label,exact:true}));
}
async function advance(title){
 const el=card();await click(el.getByRole('button',{name:'按这些条件继续',exact:true}));
 await page.locator('.display-plan[aria-label="'+title+'"]').last().waitFor();await hold(1250);
}
async function inspect(el,ms=2200){await focus(el);await point(el);await hold(ms)}
async function latestPlan(){return (await get('/v1/conversations/'+state.cid+'/messages')).events.filter(x=>x.display_plan).at(-1).display_plan}
const checkCard=()=>page.locator('.return-inspection').last();
const fixture=phase=>{const result=spawnSync('.venv/Scripts/python.exe',['scripts/journey_carrier_fixture.py',state.order,phase],{encoding:'utf8'});assert.equal(result.status,0,result.stderr)};
async function chooseField(label,value){const input=card().getByRole('spinbutton',{name:label,exact:true});await click(input);await input.fill(value);await hold(850)}
async function readCheck(key,ms=2600){
 const li=checkCard().locator('li').filter({has:page.getByText(key,{exact:true})}).first();
 await inspect(li.locator('b'));const d=li.locator('details');if(!await d.evaluate(e=>e.open))await click(d.locator('summary'));await inspect(d.locator('p').first(),ms);await inspect(d.locator('p').last(),ms);
}
async function actMerchant(op,action){await merchantLogin('digital');return post('/v1/merchant/store/orders/'+state.order+'/refunds/'+op,{action})}
try{
if(scene==='consult'){
 state={};await buyerLogin();await home('electronics');mark('start');await inspect(page.getByRole('link',{name:'问客服',exact:true}));await click(page.getByRole('link',{name:'问客服',exact:true}));
 const a=await ask('提出目标','想在柜台装个双屏，该怎么买啊？');assert(a.r.display_plan);state.cid=cid();await save();
 await inspect(card().getByRole('heading'));await selectAnswer('两块屏显示什么','两边看同一画面');await advance('电脑输出');
 await selectAnswer('电脑可用的视频输出','一个标准 HDMI 口');await advance('屏幕输入');
 await selectAnswer('第一块屏','有标准 HDMI 输入');await selectAnswer('第二块屏','有标准 HDMI 输入');await advance('显示档位');
 await selectAnswer('共同支持、准备使用的档位','1080p / 60 Hz');await advance('分配器供电');
 await selectAnswer('电脑旁可用的供电','只有 USB 供电口');await click(card().getByRole('button',{name:'按这些条件继续'}));await inspect(card().getByRole('heading'));
 await chooseField('单口输出电压（V）','5');await chooseField('该电压下单口可用电流（A）','1');await click(card().getByRole('button',{name:'按这些条件继续'}));await page.getByRole('heading',{name:/按随附电源的 5 V/}).waitFor();await inspect(card().getByRole('heading'),3400)
}else if(scene==='compare'){
 await buyerLogin();await page.goto(origin+'/?view=buyer&shop=electronics&c='+state.cid);await card().waitFor();mark('start');
 await ask('发现插座','柜子下面还有个插座，电源可以插那里。');await until(async()=> (await latestPlan()).stage===5);await inspect(card().getByRole('heading'));
 await selectAnswer('第一块屏大约距离（米）','1 米以内');await chooseField('留给第一块屏的线（米）','1.5');await selectAnswer('第二块屏大约距离（米）','2 至 2.5 米');await chooseField('留给第二块屏的另一根线（米）','0');
 await advance('双屏接线与购买清单');let q=(await latestPlan()).quote;assert.equal(q.paid,28800);assert.equal(q.upgrade.paid,27800);
 await inspect(card().locator('ul'),3100);await click(card().getByText('查看同类线材比价与库存',{exact:true}));await inspect(card().locator('table'),2700);await inspect(card().locator('tr').filter({hasText:'同长度中单价最低'}).last(),2700);await inspect(card().locator('tr').filter({hasText:'同长度可选'}).last(),2700);await inspect(card().locator('.offer-comparison'),3500);
 facts.push({baseline:q});await click(card().getByRole('button',{name:'采用优惠方案'}));await card().getByRole('button',{name:'确认支付 ¥278.00'}).waitFor();
 await inspect(card().locator('.wiring-product').first());await inspect(card().locator('.wiring-total.deal'));await click(card().getByText('购买与部分退货优惠规则',{exact:true}));await inspect(card().locator('details[open]').last(),3200);
 q=(await latestPlan()).quote;await click(card().getByRole('button',{name:'确认支付 ¥278.00'}));await page.locator('.order-panel .wiring-receipt').waitFor();const v=await detail();assert.equal(v.unit_cents,27800);state.order=v.order_ref;await save();await inspect(page.locator('.order-panel .wiring-receipt .wiring-total').last(),2700);facts.push({order:state.order,quote:q})
}else if(scene==='track'){
 await viewOrder();mark('start');const a=await ask('发货前查询','我那套东西发了没？');await readVisible(a);
 fixture('late');await page.reload();await page.locator('.order-panel').waitFor();
 const b=await ask('包裹卡在哪里','我的快递到哪儿了？好像一直没动。');const route=b.msg.locator('.route-card').first();await route.waitFor();await inspect(route.locator('figure'),4500);await inspect(route.locator('li').first(),2600);await inspect(route.locator('li').nth(1),3300);await inspect(route.locator('li').nth(2),3300);assert.match(await route.innerText(),/当前超时/);assert.match(await route.innerText(),/本站停留 1 小时/);facts.push({route:b.r.decision.routes,followups:b.r.decision.followups});state.package=(await detail()).package;await save()
}else if(scene==='arrive'){
 fixture('delivered');await viewOrder();mark('start');const a=await ask('复查异常路段','再帮我看看，快递后来动了吗？');const route=a.msg.locator('.route-card').first();await route.waitFor();await inspect(route.locator('figure'),3200);await inspect(route.locator('li').nth(1),3400);await inspect(route.locator('li').last(),2300);assert.match(await route.innerText(),/延误后到达/);facts.push({route:a.r.decision.routes})
}else if(scene==='station'){
 await viewOrder();await page.getByRole('button',{name:'查看各站停留与时效'}).waitFor();await focus(btn('查看各站停留与时效'));mark('start');await click(btn('查看各站停留与时效'));
 const dlg=page.getByRole('dialog',{name:'包裹各站时效'});await inspect(dlg.locator('figure'),3100);
 const stations=dlg.locator('.route-card li');await inspect(stations.nth(0),2500);await inspect(stations.nth(1),4200);await inspect(stations.nth(2),2500);
 const data=await get('/v1/store/visits/'+state.cid+'/route');assert.equal(data.routes[0].legs[1].dwell_state,'站内超时');assert.equal(data.routes[0].legs[1].dwell_sla,6);assert.match(await dlg.innerText(),/站内正常/);facts.push({route:data.routes});await click(btn('关闭线路详情'))
}else if(scene==='return'){
 await viewOrder();mark('start');const a=await ask('提出退货','我想退分配器，柜台外面得放价目表，里面还要收银。');assert(a.r.return_inspection);
 const ui=checkCard();if(await ui.getByLabel('选择退货商品').inputValue()!=='1')await ui.getByLabel('选择退货商品').selectOption('1');
 if(await ui.getByLabel('现在的用途').inputValue()!=='different')await ui.getByLabel('现在的用途').selectOption('different');
 await inspect(ui.getByLabel('选择退货商品'),1900);await readCheck('核验签收、时限与商品状态',1900);await inspect(ui.getByLabel('实物情况'),1800);await ui.getByLabel('实物情况').selectOption('complete');
 await readCheck('定位订单商品');await readCheck('回看当时怎么选的',3700);await readCheck('核验签收、时限与商品状态',3500);await readCheck('核算退款与满减',3600);
 await click(ui.getByRole('button',{name:'核对这件商品的退款申请'}));const pay=btn('确认申请');await waitCard(pay);await click(pay);const v=await until(async()=>{const z=await detail();return z.refunds.length&&z.refunds[0].after==='under_review'&&z});state.op=v.refunds[0].id;state.amount=v.refunds[0].amount;assert.equal(state.amount,20669);await save();await inspect(page.locator('.order-panel .order-receipt').last());facts.push({operation:v.refunds[0],checks:await ui.locator('ol').innerText()})
}else if(scene==='receipt'){
 await viewOrder();await actMerchant(state.op,'awaiting_return');await page.reload();await page.locator('.order-panel').waitFor();mark('start');await inspect(page.locator('.order-panel .order-receipt').last(),2900);await click(btn('寄回商品'));await until(async()=> (await detail()).refunds[0].return_parcel);await inspect(page.locator('.order-panel .order-receipt').last());
 await actMerchant(state.op,'receive');await actMerchant(state.op,'approved');await until(async()=> (await detail()).refunds[0].funds==='completed');await page.reload();await page.locator('.order-panel').waitFor();await inspect(page.locator('.order-panel .order-receipt').last());const v=await detail();assert.equal(v.refunds[0].amount,20669);facts.push({refund:v.refunds[0],kept:27800-v.refunds[0].amount})
}else if(scene==='dispute'){
 await viewOrder();mark('start');const a=await ask('报告另一件商品受损','剩下那根线的插头拿出来就是歪的，我想投诉。');assert(a.r.return_inspection);const ui=checkCard();if(await ui.getByLabel('选择退货商品').inputValue()!=='2')await ui.getByLabel('选择退货商品').selectOption('2');if(await ui.getByLabel('实物情况').inputValue()!=='damage')await ui.getByLabel('实物情况').selectOption('damage');
 await readCheck('核验签收、时限与商品状态');await readCheck('核算退款与满减');await click(ui.locator('.case-files summary').first());const file=ui.getByLabel('补充投诉照片');await inspect(file,1900);const filename='模拟买家附件_插头近照.jpg';await file.setInputFiles('output/数码店买家全流程/'+filename);const link=ui.getByRole('link',{name:filename});await link.waitFor();await click(ui.getByText('预览凭据',{exact:true}));await inspect(ui.getByRole('img',{name:filename}),3500);
 await type(ui.getByLabel('补充现场情况'),'刚拆开就发现插头边上有凹痕，没有插过。麻烦看看运费怎么算。');await click(ui.getByRole('button',{name:'把这些材料交给专席'}));const v=await until(async()=>{const d=await detail();return d.tickets.length&&d});state.ticket=v.tickets[0].ref;await save();await inspect(page.locator('.message').filter({hasText:'损伤原因和运费由专席复核'}).last(),3500);
 facts.push({order:v.order_ref,ticket:v.tickets[0],photo:await link.getAttribute('href'),refund:v.refunds[0]});
}else if(scene==='followup'){
 await buyerLogin();await merchantLogin('digital-desk');
 const list=await get('/v1/desk/cases');const ticket=list.cases.find(r=>r.ref===state.ticket);assert(ticket);
 const desk='/v1/desk/cases/'+ticket.id;let d=await get(desk);assert(d.ticket.evidence.return_checks.length===4);const photos=await get('/v1/merchant/complaints/'+ticket.id+'/photos');assert(photos.length);
 const sendDesk=async(action,text)=>{const c=d.case;const r=await ctx.request.post(origin+'/v1/desk/conversations/'+state.cid+'/cases/'+c.id+'/commands',{headers:{'X-Desk-Identity':d.identity.merchant+'/'+d.identity.agent},data:{action,text,expected_version:c.version,client_event_id:crypto.randomUUID()}});assert(r.ok(),await r.text());d=await get(desk)};
 if(d.case.owner==='queue')await sendDesk('claim','');
 const reply='这根线的插头近照和订单我收到了，分配器的退款是另一项。请保留线材和外包装，先不要继续插拔。我们会结合实物和交付记录核实损伤原因，再答复寄回安排及运费承担。';
 await sendDesk('reply',reply);await viewOrder();const human=page.locator('.message.human').filter({hasText:'插头近照和订单我收到了'}).last();await focus(human);mark('start');await inspect(human,3700);
 const input=page.getByLabel('工单号或升级编号');await ensureOpen(input);await focus(input);assert.equal(await input.inputValue(),state.ticket);await click(btn('查询'));const lookup=page.locator('.ticket-lookup');await lookup.getByText(/最近答复/).waitFor();await inspect(lookup,4000);
 const publicTicket=await get('/v1/tickets/'+state.ticket);assert.match(publicTicket.last_reply.text,/结合实物/);facts.push({ref:publicTicket.ref,status:publicTicket.status,last_reply:publicTicket.last_reply,photos:photos.map(p=>p.label)})
}else throw Error('unknown scene')
mark('end');assert.equal(errors.length,0);console.log('OK',scene)
}catch(err){console.error('FAIL',scene,String(err),(await page.locator('body').innerText()).slice(-1200));await page.screenshot({path:dir+'/failed.jpg'});process.exitCode=1}
finally{await ctx.close();await browser.close();await writeFile(dir+'/take.json',JSON.stringify({scene,times,waits,facts,errors,ok:!process.exitCode,order:state.order,cid:state.cid},null,2))}

