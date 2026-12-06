import assert from 'node:assert/strict';
import {chromium} from 'playwright-core';

const origin=process.argv[2];
const browser=await chromium.launch({channel:'msedge'});
try {
  const page=await browser.newPage();
  const api=page.context().request;
  const login=await api.post(origin+'/v1/account/buyer/login',{data:{username:'lin',password:'ZhidaDemo26'}});
  assert(login.ok());
  const shop=await api.post(origin+'/v1/account/buyer/shop',{data:{merchant:'electronics'}});
  assert(shop.ok());
  const res=await api.post(origin+'/v1/conversations',{data:{client_event_id:crypto.randomUUID()}});
  const {conversation_id:cid}=await res.json();
  await page.goto(origin+'/?view=buyer&shop=electronics&c='+cid);
  await page.getByRole('textbox',{name:'消息',exact:true}).fill('下单前能问你吗');
  await page.getByRole('button',{name:'发送',exact:true}).click();
  await page.getByText('客服正在整理答复或查询所需资料…',{exact:true}).waitFor();
  const reply=page.locator('.message.agent').last();
  await reply.getByText('评价这条答复',{exact:true}).click();
  await reply.getByRole('button',{name:'我信得过',exact:true}).click();
  await reply.getByRole('button',{pressed:true}).waitFor();
  await page.reload();
  await reply.getByText('评价这条答复',{exact:true}).click();
  await reply.getByRole('button',{pressed:true,name:/我信得过/}).waitFor();
  console.log('PASS: Edge saw progress before the answer, submitted feedback and restored it after reload.');
  const receiptCounts={};
  await api.post(origin+'/v1/demo/session',{data:{merchant:'electronics',buyer:'buyer-a'}});
  await page.route('**/inspections/**/checks/*',async route=>{
    const step=new URL(route.request().url()).pathname.split('/').at(-1);
    receiptCounts[step]=(receiptCounts[step]||0)+1;
    if(step==='policy' && receiptCounts[step]<=2)
      await route.fulfill({status:503,contentType:'application/json',body:'{}'});
    else await route.continue();
  });
  await page.goto(origin+'/?view=buyer&shop=electronics&c='+process.argv[3]);
  const inspection=page.locator('.return-inspection').last();
  await inspection.getByRole('button',{name:'继续核查'}).click();
  await inspection.getByText('核算退款与满减',{exact:true}).waitFor();
  assert.deepEqual(receiptCounts,{purchase:1,consultation:1,policy:3,settlement:1});
  console.log('PASS: policy read retried once, manual continuation retained earlier checks and reached settlement.');
} finally {
  await browser.close();
}
