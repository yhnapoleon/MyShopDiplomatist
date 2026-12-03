import React,{useState} from 'react';
import {ArrowUpRight,ChevronRight,MessageCircle,Palette,SlidersHorizontal} from 'lucide-react';
import {Detail,Modal} from './collection';
import {ReplaceCandidate} from './finder-controls';
import {Discovery} from './discovery';
import './finder-chat.css';

const money=cents=>'¥'+(cents/100).toLocaleString('zh-CN');
function VariantTable({products,differences,onDetails,onAsk,busy,question}){
  const apparel=products[0]?.shop==='apparel';
  const topics=[
    [/配件|包装|随附|盒内|带什么/,'包装清单'],[/版型|肩线|领口/,'商品特点'],
    [/机洗|洗护|晾晒/,'洗护'],[/面料|成分|材质/,'面料成分'],[/弹性|弹力/,'弹性'],
    [/长度|多长|尺寸/,'尺寸或长度'],[/多重|重量/,'净重'],[/接口|插口/,'接口与结构']
  ];
  const fact=(p,key)=>{
    if(key==='商品特点')return p.description;
    if(key==='示例近30天销量')return p.market&&p.market.sales_30d+' 件';
    if(key==='适用季节')return p.market?.seasons.join(' / ');
    if(key==='示例买家评价')return p.market?.reviews[0]?.text;
    return p.specs[key];
  };
  const relevant=topics.filter(([pattern,key])=>pattern.test(question)&&products.some(p=>fact(p,key))).map(([,key])=>key);
  const basic=apparel?['剪裁','面料成分','弹性']:['主要规格','接口与结构','适用条件'];
  const shown=[...new Set(relevant.length?[...relevant,basic[0]]:basic),...(products.some(p=>p.market)?['适用季节','示例近30天销量','示例买家评价']:[])].filter(key=>!differences||new Set(products.map(p=>fact(p,key))).size>1);
  return <div className="variant-table-wrap"><table className="finder-variants" aria-label="商品配色与规格对照">
    <thead><tr><th scope="col">商品 / 配色</th><th scope="col">{apparel?'版型与面料':'配置与适配'}</th></tr></thead>
    <tbody>{products.flatMap(p=>p.colors.map(v=><tr key={p.sku+v.color} data-sku={p.sku} data-color={v.color}>
      <th scope="row"><button className="variant-photo" aria-label={'查看'+p.title+' · '+v.color} onClick={()=>onDetails(p,v)}>
        <img src={v.image} alt={p.title+' · '+v.color}/><ArrowUpRight size={12}/></button>
        <span className="variant-name">{p.title}</span><span className="variant-color">{v.color}</span><b>{money(p.cents)}</b></th>
      <td><dl>{shown.map(k=><React.Fragment key={k}><dt>{k}</dt><dd>{fact(p,k)||'资料待补充'}</dd></React.Fragment>)}
        <dt>可选{apparel?'尺码':'规格'}</dt><dd>{v.available_options.join(' / ')||'暂时售罄'}</dd></dl>
        <div className="variant-actions"><button disabled={busy} onClick={()=>onAsk(p.title+' · '+v.color)}><MessageCircle size={13}/>问这款</button>
        <button onClick={()=>onDetails(p,v)}>核对规格<ChevronRight size={13}/></button></div></td>
    </tr>))}</tbody></table></div>;
}

export function FinderChat({row,current,context,question,cid,api,canSend,send,onAsk,visit}){
  const card=row.finder;
  const previews=row.product_previews||{};
  const order=[...new Set([...(context?.compared||[]),...Object.keys(previews)])];
  const products=card?.products||order.filter(sku=>previews[sku]).map(sku=>previews[sku]);
  const [replace,setReplace]=useState(null),[differences,setDifferences]=useState(false);
  const [detail,setDetail]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const active=card&&current&&!visit?.order_ref;
  const blocked=busy||!canSend;
  async function run(fn){setBusy(true);setError('');try{await fn();}catch(e){setError(e.message);}finally{setBusy(false);}}
  function update(change){
    setReplace(null);
    return run(async()=>{await api('/v1/store/finder/'+cid,{expected_seq:row.seq,...change});if(change.anchor)setDetail(null);});
  }
  function compare(sku){
    const pair=card.compared;
    if(pair.includes(sku)){
      if(card.version===2||pair.length>1)update({compared:pair.filter(k=>k!==sku)});
    }else if(pair.length===2)setReplace(sku);
    else update({compared:[...pair,sku]});
  }
  async function open(p,v){
    await run(async()=>{
      const {products}=await api('/v1/store');
      const item=products[p.sku];
      if(!item)throw Error('这款商品已经下架，可继续向客服询问。');
      const option=(v.option&&item.stock[v.option]>0?v.option:null)||item.options.find(o=>(item.option_colors?.[o]||item.color)===v.color&&item.stock[o]>0&&o===item.default_option)
        ||item.options.find(o=>(item.option_colors?.[o]||item.color)===v.color&&item.stock[o]>0)
        ||item.options.find(o=>(item.option_colors?.[o]||item.color)===v.color);
      if(!option)throw Error('这个配色已经下架，可继续向客服询问。');
      setDetail({sku:p.sku,item,option});
    });
  }
  const discovery=card?.version===2;
  const showTable=!card||(!discovery&&!active)||active&&discovery&&card.compared.length===2;
  const brief=card||context;
  async function exploreRelation(sku,relation){
    if(active)return update({anchor:sku,relation});
    if(visit?.order_ref)return run(async()=>{
      const result=await api('/v1/store/finder',{purpose:'随便看看',anchor:sku,relation,client_event_id:crypto.randomUUID()});
      location.assign('/?view=buyer&shop='+detail.item.shop+'&c='+result.conversation_id);
    });
    setDetail(null);
    return send({text:'我看上了'+detail.item.title+'，想'+detail.item.relation_actions[relation]+'，按我已经说过的偏好推荐。'});
  }
  const buy=(product,option,shopping_brief)=>run(async()=>{
    const path=visit?.order_ref?'/v1/store/visits':'/v1/store/visits/'+cid+'/from-advice';
    const result=await api(path,{product,option,quantity:1,shopping_brief,...(visit?.order_ref?{client_event_id:crypto.randomUUID()}:{})});
    location.assign('/?view=order&shop='+detail.item.shop+'&c='+result.conversation_id);
  });
  return <section aria-busy={busy} className="finder-chat" aria-label={card?'会话选购清单':'相关商品配色'}>
    <header><span className="finder-emblem">{card?<SlidersHorizontal size={19}/>:<Palette size={19}/>}</span>
      <div><strong>{card?(card.purpose==='随便看看'?'店内选购':card.purpose+'选购清单'):'商品配色与规格'}</strong>
        {card&&<small>{discovery?'':(card.budget_yuan?money(card.budget_yuan*100)+' 以内':'不限预算')+' · '}{card.candidates.length} 款可选{card.scene_only?' · 仅限本场景':''}</small>}</div></header>
    {busy&&!detail&&<p role="status" className="finder-writing">客服正在结合商品资料整理建议…</p>}
    {discovery&&active&&card.compared.length===2&&Object.values(card.compare_matches||{}).some(v=>v.length>0)&&
      <div className="compare-taste"><strong>和你偏好的吻合度</strong>{card.products.map(p=><span key={p.sku}>{p.title} · {card.compare_matches[p.sku]?.join('，')||'未命中已知偏好'}</span>)}</div>}
    {discovery&&<Discovery key={row.seq} {...{card,active,blocked,update,onDetails:open,onAsk,onCompare:compare}}>
      {replace&&<ReplaceCandidate products={Object.fromEntries(card.candidates.map(p=>[p.sku,p]))} id={replace} pair={card.compared}
        onCancel={()=>setReplace(null)} onReplace={old=>update({compared:card.compared.map(k=>k===old?replace:k)})}/>}
    </Discovery>}
    {card&&!discovery&&active&&<div className="discovery-tools"><button disabled={blocked} onClick={()=>update({scene_only:true,compared:[]})}>按当前场景重新挑选</button></div>}
    {showTable&&products.length>1&&<button type="button" className="chat-difference" role="switch" aria-checked={differences} onClick={()=>setDifferences(!differences)}>只看差异</button>}
    {showTable&&products.length>0&&<VariantTable {...{products,differences,question,onDetails:open,onAsk,busy:blocked}}/>}
    {showTable&&active&&products.length>0&&<div className="chat-followups">{['比较配色',products[0].shop==='apparel'?'比较版型':'比较接口'].map(label=>
      <button key={label} disabled={blocked} onClick={()=>send({text:'帮我'+label+'：'+products.map(p=>p.title).join('、')+'。'})}>{label}<ArrowUpRight size={13}/></button>)}</div>}
    {discovery&&Object.keys(previews).length>0&&<details className="discovery-answer"><summary>本次答复涉及的商品与配色</summary>
      <VariantTable products={Object.values(previews)} differences={false} {...{question,onDetails:open,onAsk,busy:blocked}}/></details>}
    {error&&!detail&&<p role="alert">{error}</p>}
    {detail&&<Modal title="商品详情" close={()=>{setDetail(null);setError('')}}><Detail api={api} cid={cid} onStyle={exploreRelation} key={detail.sku} id={detail.sku} p={detail.item} initialOption={detail.option} busy={busy}
      brief={{anchor:brief?.candidates?.some(p=>p.sku===detail.sku)?brief.anchor:null,relation:brief?.relation,requirements:brief?.candidates?.some(p=>p.sku===detail.sku)?brief.requirements:[],purpose:brief?.purpose||'咨询选购',budget_yuan:brief?.budget_yuan??null,compared:brief?.compared||[],filters:brief?.filters||{},scene_only:brief?.scene_only}} buy={buy}/>{error&&<p role="alert">{error}</p>}</Modal>}
  </section>;
}
