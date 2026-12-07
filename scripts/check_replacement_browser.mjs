import assert from 'node:assert/strict';
import {chromium} from 'playwright-core';

const [origin,cid,order,caseId,ref] = process.argv.slice(2);
const browser = await chromium.launch({channel:'msedge'});
try {
  const staff = await browser.newContext();
  const buyer = await browser.newContext();
  staff.setDefaultTimeout(15000);
  buyer.setDefaultTimeout(15000);
  async function post(ctx,path,data) {
    const result = await ctx.request.post(origin+path,{data});
    assert(result.ok(),await result.text());
  }
  await post(staff,'/v1/account/merchant/login',{username:'digital',password:'ZhidaDemo26'});
  await post(buyer,'/v1/account/buyer/login',{username:'lin',password:'ZhidaDemo26'});
  await post(buyer,'/v1/account/buyer/shop',{merchant:'electronics'});
  const desk = await staff.newPage();
  const ops = await staff.newPage();
  const shop = await buyer.newPage();
  const open = (page,view,args)=>page.goto(origin+'/?view='+view+'&shop=electronics&'+args);
  const button = (page,name)=>page.getByRole('button',{name,exact:true});
  await open(desk,'desk','case='+caseId);
  await button(desk,'领取工单').click();
  await desk.getByRole('button',{name:/^补寄一件/}).click();
  await desk.getByText(/补寄商品行.*等待仓库发货/).waitFor();
  await desk.locator('#ticket-actions textarea').fill('同款补寄已登记，运单会显示在订单页。');
  await button(desk,'办结并告知买家').click();
  await desk.getByText('已办结',{exact:true}).first().waitFor();
  await open(shop,'order','c='+cid);
  const receipt = shop.locator('.order-panel .order-receipt').filter({hasText:'售后补寄'});
  await receipt.getByText('售后补寄 · 等待仓库发货').waitFor();
  const reserved = await receipt.innerText();
  await open(ops,'operations','order='+order);
  await button(ops,'发出补寄商品').click();
  const scan = button(ops,'模拟下一站承运扫描');
  await scan.waitFor();
  await shop.reload();
  const tracking = receipt.getByRole('button',{name:/追踪补寄包裹 RP-/});
  await tracking.click();
  const dialog = shop.getByRole('dialog',{name:'包裹各站时效'});
  await dialog.locator('.route-card').waitFor();
  const map = await dialog.innerText();
  assert(map.includes('东莞仓') && map.includes('南山站'));
  if(process.env.REPLACEMENT_MAP_IMAGE)await dialog.screenshot({path:process.env.REPLACEMENT_MAP_IMAGE});
  const transit = await receipt.innerText();
  await button(dialog,'关闭线路详情').click();
  // After the warehouse ships, stay on the buyer's page while the carrier advances.
  await receipt.getByText(/售后补寄 · 已签收/).waitFor({timeout:45000});
  console.log(JSON.stringify({reserved,transit,delivered:await receipt.innerText(),map,order,ref}));
} finally {
  await browser.close();
}
