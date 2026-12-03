import React,{useRef,useState} from 'react';
import {Check,ChevronDown,Headset,Store,UserRound,X} from 'lucide-react';

const groups=[
  ['买家',[['lin','小林','林'],['chen','小陈','陈']]],
  ['商户',[['qinglan','青岚服饰','青'],['digital','数码配件店','数']]],
  ['坐席',[['qinglan-desk','青岚服饰坐席','青'],['digital-desk','数码店坐席','数']]],
];
const icons=[UserRound,Store,Headset];

export function IdentityMenu({account,onSelect}){
  const dialog=useRef(null), [busy,setBusy]=useState(false),[error,setError]=useState('');
  const current=groups.flatMap(g=>g[1]).find(p=>p[0]===account.account);
  async function choose(id,side){
    if(id===account.account){dialog.current.close();return;}
    setBusy(true);setError('');
    try {await onSelect({id,side});}
    catch(e){setError(e.message);setBusy(false);}
  }
  return <div className="persona-control">
    <button type="button" className="persona-trigger" aria-label={'切换身份，当前'+(current?.[1]||account.account)} aria-haspopup="dialog" onClick={()=>dialog.current.showModal()}>
      <span className={'avatar avatar-'+account.account}>{current?.[2]||'我'}</span><span>{current?.[1]||account.account}</span><ChevronDown size={14}/>
    </button>
    <dialog ref={dialog} className="persona-dialog" aria-label="切换演示身份" onClick={e=>{if(e.target===dialog.current&&!busy){const r=e.target.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.current.close();}}}>
      <header><h2>切换身份</h2><button aria-label="关闭身份选择" onClick={()=>dialog.current.close()}><X size={17}/></button></header>
      {groups.map(([group,people],i)=>{const Icon=icons[i];return <section key={group}><h3><Icon size={14}/>{group}</h3>
        {people.map(([id,label,glyph])=><button key={id} data-persona={id} disabled={busy} aria-pressed={id===account.account} onClick={()=>choose(id,i?'merchant':'buyer')}>
          <span className={'avatar avatar-'+id}>{glyph}</span><span>{label}</span>{id===account.account&&<Check size={16}/>}</button>)}</section>;})}
      {error&&<p role="alert">{error}</p>}
    </dialog>
  </div>;
}
