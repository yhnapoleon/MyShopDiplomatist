import React from 'react';
import {
  ArrowRight, ArrowRightLeft, BookOpen, Cable, Check, ChevronRight, CircleHelp,
  CreditCard, Headphones, LoaderCircle, Package, RotateCcw, ScanSearch,
  Smartphone, Sun, Unplug, WashingMachine, Zap,
} from 'lucide-react';

const garments = {
  '常规款': ['regular', '白色 · 直身针织'],
  '联名款': ['collab', '蓝色 · 宽松落肩'],
};

const choices = {
  '清洗方式': [WashingMachine, '对照洗标，查看水温与清洗要求'],
  '晾晒方式': [Sun, '查看晾干方式与烘干限制'],
  '有线快充': [Zap, '核对快充协议与所需线材'],
  '普通有线充电': [Cable, '按手机和接口核对连接'],
  '无线充电': [Smartphone, '查该型号的无线充电记录'],
  '已解决': [Check, '', 'primary'],
  '已解决，记住这个对象': [Check, '下次使用指导会带入这个对象'],
  '还没解决，继续排查': [ScanSearch, '沿用本次条件继续核对'],
  '确认申请': [Check, '', 'primary'],
  '取消预览': [RotateCcw, '', 'quiet'],
  '查看另一项': [BookOpen, '', 'quiet'],
  '重新选择对象': [ArrowRightLeft, '', 'quiet'],
  '其他或不确定': [CircleHelp, '', 'quiet'],
  '仍有疑问，带记录找店员': [Headphones, '', 'quiet'],
  '这次帮别人查': [ArrowRightLeft, '', 'quiet'],
  '忘记常用对象': [RotateCcw, '', 'quiet'],
};

export function ActionChoice({label, action, disabled, pending, onClick}){
  const garment = garments[label];
  const [Icon, detail, tone='standard'] = choices[label] ||
    (action==='select_line' || action==='select_refund_line' ? [Package] :
      /USB|Lightning/i.test(label) ? [Unplug] :
      /iPhone|Pixel|手机/i.test(label) ? [Smartphone] : [ArrowRight]);
  const style = garment ? 'product' : tone;
  return <button type="button" className="action-choice" data-style={style}
    aria-label={label} disabled={disabled} aria-busy={pending||undefined} onClick={onClick}>
    {garment ? <div className="choice-photo"><img src={'/catalog/'+garment[0]+'.webp'} alt=""/></div> :
      <span className="choice-symbol"><Icon size={18}/></span>}
    <span className="choice-copy"><strong>{label}</strong>
      {(garment || detail) && <small>{garment?.[1] || detail}</small>}
    </span>
    {pending ? <LoaderCircle size={16} className="choice-spinner"/> :
      style!=='quiet' && <ChevronRight size={15} className="choice-arrow"/>}
  </button>;
}

export function RefundReceipt({preview:p}){
  const money=c=>new Intl.NumberFormat('zh-CN',{style:'currency',currency:p.currency||'CNY'}).format(c/100);
  return <div className="ix-receipt">
    <div className="receipt-total"><span>预计退款</span><strong>{money(p.amount_cents)}</strong></div>
    <dl><dt>商品</dt><dd>{p.label} × {p.quantity}</dd>
      <dt>订单</dt><dd>{p.order_ref}</dd>
      {p.payment_summary && <><dt>退回方式</dt><dd><CreditCard size={14}/>{p.payment_summary}</dd></>}
    </dl>
  </div>;
}
