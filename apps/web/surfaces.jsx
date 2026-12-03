import {DisplayPlan} from './display-plan';
import {ShopAnswer} from './shop-answer';
import {BookOpen, CheckCheck, ClipboardList, SlidersHorizontal} from 'lucide-react';
import {ActionChoice, RefundReceipt} from './action-choice';
import React, {createContext, useContext, useMemo, useRef} from 'react';
import {A2uiSurface, createComponentImplementation} from '@a2ui/react';
import {Catalog, MessageProcessor} from '@a2ui/web_core';
import {CommonSchemas} from '@a2ui/web_core/v1_0';
import {basicCatalog} from '@a2ui/web_core/catalogs/basic/v1';
import {z} from 'zod';
import {GuideTrail} from './verification';
import {Evidence} from './knowledge';
import './surfaces.css';

const Binding = createContext(null);
const names = {
  DisplayPlan:'双屏布线咨询',
  VariantPicker:'选择款式', ProductSearch:'确认商品', DevicePicker:'补充设备型号', CablePicker:'补充线材接口',
  VariantCompare:'尺码对照', CompatibilityMatrix:'设备兼容性', OrderPicker:'选择订单商品',
  PackageTimeline:'包裹轨迹', RefundPreview:'核对退款申请', TicketStatus:'工单进展', UseGuide:'商品使用指导',
};
const skuNames = {regular:'常规款', collab:'联名款'};

function Facts({headers, rows, layout, title}) {
  if (!rows.length) return null;
  if (layout === 'list') return <div className="service-records">{rows.map((cells, i) =>
    <dl key={i}>{cells.map((cell,j) => <React.Fragment key={j}><dt>{headers[j]}</dt><dd>{cell}</dd></React.Fragment>)}</dl>)}</div>;
  return <div className="service-table"><table aria-label={title}><thead><tr>{headers.map(h=><th key={h}>{h}</th>)}</tr></thead>
    <tbody>{rows.map((cells,i)=><tr key={i}>{cells.map((cell,j)=><td key={j} data-label={headers[j]}>{cell}</td>)}</tr>)}</tbody></table></div>;
}

function CardBody({name, summary}) {
  const {row, layout, api, cid, preview, busy} = useContext(Binding);
  if(name==="DisplayPlan")return <DisplayPlan row={row} cid={cid} api={api} busy={preview||busy}/>;
  const evidence = row.evidence || [];
  const repeatsTitle=typeof summary==='string'&&summary.replace(/[。！：:\s]+$/,'')===(row.ui.title||names[name]);
  const description=repeatsTitle?null:row.author==='customer_llm'?<ShopAnswer text={summary}/>:<p>{summary}</p>;
  const source = e => preview ? '示例资料' : <Evidence row={e} cid={cid} api={api}/>;
  let headers = [], rows = [];
  if (name === 'VariantCompare') {
    headers = ['款式','尺码','袖长','原表'];
    rows = evidence.filter(e=>e.fields && e.size).map(e=>[skuNames[e.sku] || e.sku, e.size,
      [e.fields.sleeve_cm ?? e.fields.value, e.fields.unit].join(' '), source(e)]);
  } else if (name === 'CompatibilityMatrix') {
    headers = ['设备','用途 / 协议','原表线材','该组合结果','依据'];
    rows = evidence.filter(e=>e.fields?.device).map(e=>[
      e.fields.device,[e.fields.usage,e.fields.protocol].filter(Boolean).join(' · '),
      e.fields.cable || '原表未限定',e.fields.result,source(e)]);
  } else if (name === 'PackageTimeline') {
    headers = ['包裹','状态','最近扫描','来源'];
    rows = evidence.flatMap(e=>(e.packages || []).map(p=>[p.package,p.status,p.scanned_at,p.source]));
  } else if (name === 'RefundPreview') {
    const p = row.refund_preview;
    headers = ['订单','商品','件数','预计申请金额'];
    rows = [[p.order_ref,p.label,p.quantity,(p.amount_cents / 100).toFixed(2) + ' ' + p.currency]];
  }
  const Icon=name==='RefundPreview'?ClipboardList:name==='UseGuide'?BookOpen:SlidersHorizontal;
  return <section className="service-body" aria-label={names[name]}>
    <div className="service-card-heading"><span className="task-emblem"><Icon size={19}/></span><h3>{row.ui.title || names[name]}{name === 'TicketStatus' && ' · ' + row.ticket_ref}</h3></div>
    {name==='UseGuide'&&<GuideTrail ui={row.ui} evidence={evidence}/>}
    {name!=='RefundPreview' && row.ui.order !== 'facts_first' && description}
    {name==='RefundPreview' && layout!=='list'?<RefundReceipt preview={row.refund_preview}/>:<Facts title={names[name]} layout={layout} headers={headers} rows={rows}/>}
    {name==='RefundPreview'&&description?<details className="refund-explanation"><summary>查看申请说明</summary>{description}</details>:row.ui.order === 'facts_first' && description}
    {(!rows.length || name === 'TicketStatus') && evidence.filter(e=>e.segment_id).map(e=>
      <React.Fragment key={e.segment_id}>{source(e)}</React.Fragment>)}
  </section>;
}

const bodies = Object.keys(names).map(name=>createComponentImplementation({
  name, schema:z.object({summary:CommonSchemas.DynamicString}),
}, ({props})=><CardBody name={name} summary={props.summary}/>));

// Keep the action resolved by A2UI, including the original case, version and opaque choice reference.
const serviceButton = createComponentImplementation({
  name:'Button', schema:basicCatalog.components.get('Button').schema,
}, ({props,context})=>{
  const {components, busy, valid} = useContext(Binding);
  const id=context.componentModel.id;
  const button=components.get(id);
  const label=components.get(button?.child)?.text;
  const [pressed,setPressed]=React.useState(false);
  React.useEffect(()=>{if(!busy)setPressed(false);},[busy]);
  if(typeof label!=='string')return null;
  return <ActionChoice label={label} action={button.action?.event?.name} disabled={!valid||busy||props.isValid===false}
    pending={busy&&pressed} onClick={()=>{setPressed(true);props.action?.();}}/>;
});

const actions = createComponentImplementation({
  name:'ActionGroup', schema:z.object({items:CommonSchemas.ChildList}),
}, ({props,buildChild})=>{
  const {valid,chosenLabel} = useContext(Binding);
  if (!valid) return <div className="closed-options"><CheckCheck size={15}/>{chosenLabel?'已选 · '+chosenLabel:'此组选项已关闭'}</div>;
  return <div className="task-choices">{props.items.map(id=><React.Fragment key={id}>{buildChild(id)}</React.Fragment>)}</div>;
});

const catalog = new Catalog('urn:merchant-service:catalog:v1', '1.0', [
  basicCatalog.components.get('Column'),basicCatalog.components.get('Text'),serviceButton,actions,...bodies,
], []);

export function BuyerSurface({row, nextReply, layout, cid, api, valid=true, busy=false, send, preview=false, fallback}) {
  const handler = useRef(null);
  handler.current = msg => {
    if (valid && !busy && msg.action) send?.({action:msg.action.name, ...msg.action.context});
  };
  const surface = useMemo(()=>{
    if (row.ui?.schema !== 1 || !Array.isArray(row.ui.messages) ||
        (row.ui.preset === 'refund_preview' && !row.refund_preview?.id) || layout === 'text') return null;
    const processor = new MessageProcessor([catalog], undefined, {
      unifiedOutbound:true, outboundListener:msg=>handler.current(msg),
    });
    try {
      const errors = processor.processMessagesWithErrors(row.ui.messages);
      if (errors.length) return null;
      return processor.getSurface(row.ui.messages[0].createSurface.surfaceId);
    } catch { return null; }
  }, [row.ui, layout === 'text']);
  const components=useMemo(()=>new Map((surface ? row.ui.messages : []).flatMap(m=>m.updateComponents?.components||[]).filter(c=>c?.id).map(c=>[c.id,c])),[surface,row.ui]);
  const chosenLabel=nextReply?.role==='buyer'&&nextReply.case_id===row.case_id&&
    [...components.values()].some(c=>c.component==='Text'&&c.text===nextReply.text)?nextReply.text:null;
  if (!surface) return fallback;
  const chosen = layout === 'merchant' || !layout ? row.ui.layout : layout;
  return <Binding.Provider value={{row, components, chosenLabel, layout:chosen, cid, api, valid, busy, preview}}>
    <div className="service-card" data-preset={row.ui.preset} data-step={row.ui.step} data-layout={chosen} data-preference={layout || 'merchant'}>
      <A2uiSurface surface={surface}/>
    </div>
  </Binding.Provider>;
}
