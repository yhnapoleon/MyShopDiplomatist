import {FinderChat} from './finder-chat';
import {BodyFitCard} from './body-fit';
import {ShopAnswer} from './shop-answer';
import {ReturnInspection} from './return-inspection';
import {CaseFiles} from './case-files';
import {Access,DecisionCard,Profile,AdvisorDesk} from './advisor';
import React, {useEffect, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ReleaseDesk} from './releases';
import {Evidence, KnowledgeDesk} from './knowledge';
import './style.css';
import {Desk, TicketLookup} from './desk';
import {MoneyChecks,WorkSteps} from './verification';
import {DisplayPlan} from './display-plan';
import {BuyerSurface} from './surfaces';
import {BuyerHome, MerchantHome, PortalNav, shopNames as shops} from './portal';

import {ArrowRight,ArrowUp,BookOpen,ChevronDown,Headphones,LoaderCircle,MessageCircle,ReceiptText,ShoppingBag,Sparkles,Truck} from 'lucide-react';
import {OrderPanel,OrderOperations} from './store';
import './studio.css';
import './store.css';
import './portal.css';
import './service-demo.css';
import './buyer-interactions.css';

const kinds = {advice:'选购顾问',exchange:'换货',fit: '尺码比较', knowledge: '商品与政策', shipment: '包裹查询', refund: '售后退款', complaint: '投诉接待'};
const phases = {open: '办理中', waiting_user: '待你补充', resolved: '已办结'};

const base = '/v1/conversations';
const initialId = () => new URL(location.href).searchParams.get('c');

async function api(url, body, headers={}, signal) {
  const response = await fetch(url, body === undefined ? {headers,signal} : {
    method: 'POST', headers: {'Content-Type': 'application/json', ...headers}, body: JSON.stringify(body),signal
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = Error(typeof data.detail === 'string' ? data.detail : '请求失败，请重试。');
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function caseTitle(item) {
  const order = item.state.selected?.order_ref || item.state.query?.order_ref;
  const goal = item.goal || kinds[item.kind] || '客服事项';
  return order && !goal.includes(order) ? goal + ' · ' + order : goal;
}

function caseStatus(item) {
  if (item.phase === 'resolved') return '已办结';
  if (item.owner === 'queue') return '等待人工接手';
  if (item.owner && item.owner !== 'bot') return '人工办理中';
  return phases[item.phase] || '办理中';
}

function App({account}) {
  const [view,setView]=useState({actor:{buyer:account.principal,merchant:account.merchant},id:initialId(),key:0});
  function open(actor, id) {
    const url = new URL(location.href);
    url.searchParams.set('view','buyer');
    if(id!==initialId()){
      url.searchParams.delete('order');
      url.searchParams.delete('product');
    }
    url.searchParams.delete('demo');
    if (id) url.searchParams.set('c', id);
    else url.searchParams.delete('c');
    history.replaceState(null, '', url);
    setView(v => ({actor, id, key: v.key + 1}));
  }
  return <Shop key={view.key} actor={view.actor} requestedId={view.id}
    open={id=>open(view.actor,id)} authBusy={false} authError=""/>;
}

class MessageBoundary extends React.Component {
  state = {failed:false};
  static getDerivedStateFromError(){return {failed:true};}
  componentDidCatch(error){console.error('buyer-message-render', this.props.seq, error.message);}
  render(){
    if(this.state.failed)return <div data-message-fallback><p>{this.props.text}</p><small>这条消息的互动卡片暂时无法显示，可以继续向客服提问。</small></div>;
    return this.props.children;
  }
}

function ReplyFeedback({row,cid}){
  const [choice,setChoice]=useState(row.feedback),[saving,setSaving]=useState(false),[issue,setIssue]=useState('');
  async function rate(value){
    setSaving(true);
    try{const result=await api('/v1/conversations/'+cid+'/replies/'+row.seq+'/feedback',{choice:value});
      setChoice(result.choice);setIssue('');
    }catch{setIssue('反馈暂未保存，可以再试一次。');}finally{setSaving(false);}
  }
  return <details className="reply-feedback"><summary>评价这条答复</summary>
    <small>就这条答复，您觉得依据够吗？</small>
    {[['trust','我信得过'],['verify','还想再核实']].map(([v,label])=><button type="button" key={v} className="option"
      disabled={saving} aria-pressed={choice===v} onClick={()=>rate(v)}>{choice===v?'✓ ':''}{label}</button>)}
    {issue&&<small role="alert">{issue}</small>}</details>;
}

function MessageContent({row, nextReply, layout, corrected, cid, canSend, validChoice, validSurface,
  currentCard, item, send, refundDecisions, visit, setError, latest, cases, resume, finderRow, lastPlan, finderContext, buyerQuestion, askProduct}) {
  return <>
    {corrected&&<strong className="corrected-fit">这条选码建议已更正，请以下方重新核对的结果为准。</strong>}
    <BuyerSurface row={row} nextReply={nextReply} cid={cid} api={api} layout={layout}
    busy={!canSend || (!!row.display_plan && (row.seq!==lastPlan?.seq || !!visit?.order_ref))} valid={validChoice} send={command => send(currentCard && command.preview_id === row.refund_preview.id
      ? {...command, expected_version: item.version} : command)} fallback={<>{row.display_plan?<DisplayPlan row={row} cid={cid} api={api} busy={!canSend || row.seq!==lastPlan?.seq || !!visit?.order_ref}/>:row.author==='customer_llm'&&layout!=='text'?<ShopAnswer text={row.text}/>:row.text}
    {Array.isArray(row.evidence) && row.evidence.some(x => x?.source || x?.segment_id) && <div className="sources">{row.evidence.filter(Boolean).map((x, index) =>
      <Evidence key={x.segment_id || index} row={x} cid={cid} api={api}/>)}</div>}
    {row.ui?.preset === 'guide_invitation' && <>
      {row.ui.suggested && <button className="option" disabled={!canSend || !validChoice} onClick={()=>send({action:'start_guide',target:row.ui.suggested,...row.ui.fields,temporary:row.ui.temporary})}>按{[row.ui.suggested,row.ui.fields?.topic,row.ui.fields?.cable].filter(Boolean).join(' · ')}排查</button>}
      <button className="option" disabled={!canSend || !validChoice} onClick={()=>send({action:'start_guide',temporary:row.ui.temporary,choose_object:true})}>{row.ui.label} · 自选对象</button></>}
    {row.ui?.preset === 'use_guide' && (row.ui.choices || []).map(choice=><button key={choice.ref} className="option"
      disabled={!canSend || !validChoice} onClick={()=>send({action:'guide_choice',case_id:row.case_id,
        expected_version:row.version,surface_ref:row.ui.surface_ref,opaque_ref:choice.ref})}>{choice.label}</button>)}
    {row.surface?.choices?.map((choice, i) => <button key={choice.ref} className="option" disabled={!canSend || !validSurface}
      onClick={() => send({action: 'select_line', case_id: row.case_id, opaque_ref: choice.ref,
        surface_ref: row.surface.ref, expected_version: row.version})}>{i + 1}. {choice.label} · {choice.order_ref}</button>)}
    {row.surface && !validSurface && <small>此列表已失效，可从会话事项继续办理。</small>}
    {row.refund_choices?.map((choice, i) => <button key={choice.ref} className="option"
      disabled={!canSend || item?.owner !== 'bot' || item?.version !== row.version}
      onClick={() => send({action: 'select_refund_line', case_id: item.id, expected_version: row.version,
        surface_ref: choice.surface_ref, opaque_ref: choice.ref})}>{i + 1}. {choice.label} · {choice.order_ref}</button>)}
    {row.offer && <div className="refund-actions"><button disabled={!canSend || item?.version !== row.version || item?.state.offer?.id !== row.offer.offer_id}
      onClick={()=>send({text:'确认办理',case_id:row.case_id,expected_version:row.version})}>确认办理</button></div>}
    {row.refund_preview?.id && <div className="refund-actions">
      {[['confirm_refund', '确认申请'], ['cancel_refund', '取消预览']].map(([action, label]) =>
        <button className="option" key={action} disabled={!canSend || item?.owner !== 'bot' ||
          item?.phase === 'resolved' || !currentCard}
          onClick={() => send({action, case_id: item.id, preview_id: row.refund_preview.id,
            expected_version: item.version})}>{label}</button>)}
    </div>}
    </>}/>
    {row.refund_preview && refundDecisions.has(row.refund_preview.id) && <small>
      {refundDecisions.get(row.refund_preview.id) === 'cancel' ? '这份退款预览已撤销' : '这份退款申请已登记'}
    </small>}
    {layout!=='text'&&<><WorkSteps steps={row.checks_performed}/><MoneyChecks row={row}/></>}
    {row.return_inspection&&<ReturnInspection row={row} cid={cid} api={api} current={item?.owner==='bot' && item?.phase!=='resolved' && !item?.state?.inspection_actions}/>}
    {(row.finder||row.product_previews)&&<FinderChat row={row} current={finderRow?.seq===row.seq} context={finderContext} question={buyerQuestion} cid={cid} api={api} canSend={canSend} send={send} onAsk={askProduct} visit={visit}/>}
    {Object.entries(row.body_fits||{}).map(([sku,fit])=><BodyFitCard key={sku} fit={fit}/>)}
    <DecisionCard decision={row.decision||row.refund_preview?.policy_decision} busy={!canSend} send={(row.decision?.action || row.decision?.actions) && !validChoice?null:text=>send({text,...((row.decision?.action || row.decision?.actions)?{case_id:row.case_id,expected_version:row.version}:{})})}
      buy={corrected?null:async p=>{try{const catalog=await api('/v1/store');const selection={product:p.sku,option:p.size||catalog.products[p.sku].default_option,quantity:1};
        if(finderContext?.candidates.some(item=>item.sku===p.sku)){
          const {purpose,budget_yuan,compared,filters,scene_only,anchor,relation,requirements}=finderContext;
          selection.shopping_brief={purpose,budget_yuan,compared,filters,scene_only,anchor,relation,requirements};
        }
        const v=visit?.order_ref?await api('/v1/store/visits',{...selection,client_event_id:crypto.randomUUID()}):await api('/v1/store/visits/'+cid+'/from-advice',selection);location.assign('/?view=order&shop='+catalog.products[p.sku].shop+'&c='+v.conversation_id);}catch(e){setError(e.message);}}}/>
    {row.case_choices?.map(choice => <button key={choice.id} className="option"
      disabled={!canSend || latest?.seq !== row.seq || !cases.some(c => c.id === choice.id)}
      onClick={() => resume(choice.id)}>{choice.label}</button>)}
  </>;
}

function Shop({actor, requestedId, identify, open, authBusy, authError}) {
  const [mobilePanel,setMobilePanel]=useState('order');
  const productRef=new URLSearchParams(location.search).get('product');
  const [enteredProduct,setEnteredProduct]=useState(null);
  const [cid, setCid] = useState('');
  const [events, setEvents] = useState([]);
  const [current, setCurrent] = useState(null);
  const [draft, setDraft] = useState('');
  const [questionProduct,setQuestionProduct]=useState('');
  const composer=useRef(null);
  const askProduct=label=>{setQuestionProduct(label);composer.current?.focus();};
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [online, setOnline] = useState(false);
  const [loading, setLoading] = useState(Boolean(actor));
  const [sale, setSale] = useState(null);
  const linkedOrder = new URLSearchParams(location.search).get('order');
  const linkedParcel = new URLSearchParams(location.search).get('parcel');
  const orderContext = [linkedOrder,linkedParcel].filter(Boolean).join(' ');
  const orderMode=new URLSearchParams(location.search).get('view')==='order';
  const [visit,setVisit]=useState(null);
  const [checkoutBusy,setCheckoutBusy]=useState(false);
  const [panelOpen, setPanelOpen] = useState(false);
  const [recent, setRecent] = useState([]);
  const [prefs, setPrefs] = useState({layout:'merchant', service_mode:'merchant'});
  const [savingPrefs, setSavingPrefs] = useState(false);
  const end = useRef(null);
  const pending = useRef(null);
  const inFlight = useRef(false);
  const keyboardStep = useRef(null);
  const syncMessages = useRef(null);
  const [watchKey,setWatchKey]=useState(null),[steps,setSteps]=useState([]),[progressNote,setProgressNote]=useState('');
  const actorShop = actor?.merchant || defaults.merchant;
  const cases = current?.cases || [];
  const linkedCase = new URLSearchParams(location.search).get('case');
  const active = cases.find(item => item.id === current.active_case_id);
  const live = active?.kind === 'shipment' ? current.shipment : null;
  const locked = busy || authBusy || savingPrefs || checkoutBusy;
  const canSend = Boolean(cid) && !locked;

  useEffect(()=>{
    if(!visit?.order_ref)return;
    let alive=true;
    async function refreshPurchase(){
      try{const next=await api('/v1/store/visits/'+cid);if(alive)setVisit(next);}
      catch(e){if(alive)setError(e.message);}
    }
    window.addEventListener('focus',refreshPurchase);
    const timer=setInterval(refreshPurchase,1800);
    return ()=>{alive=false;clearInterval(timer);window.removeEventListener('focus',refreshPurchase);};
  },[cid,visit?.order_ref]);
  async function readRecent() {
    try {
      const data = await api(base);
      setRecent(data.conversations);
    } catch (e) {
      setError(e.message);
    }
  }
  useEffect(() => {
    if (!actor) return;
    let alive = true, stream;
    async function load() {
      const id = requestedId || (await api(base, {client_event_id: crypto.randomUUID()})).conversation_id;
      if (!alive) return;
      const path = base + '/' + encodeURIComponent(id);
      let after = 0;
      async function historyRows(){
        const rows=[];
        let page;
        do {
          page=await api(path+'/messages?after_seq='+after);
          rows.push(...page.events);
          after=page.next_cursor;
        } while(page.events.length===100 && alive);
        return rows;
      }
      const snapshot=()=>api(path+'/current?view=instances');
      const readPurchase=()=>orderMode?api('/v1/store/visits/'+id).catch(e=>{
        if(e.status===404)return null;
        throw e;
      }):null;
      const [rows,initialState,savedPrefs,purchase,storefront]=await Promise.all([
        historyRows(),snapshot(),api('/v1/buyer/preferences'),readPurchase(),productRef?api('/v1/store'):null
      ]);
      if (!alive) return;
      const state=initialState.seq<after?await snapshot():initialState;
      if (!alive) return;
      if(orderMode && !purchase){
        setMobilePanel('chat');
        setError('这段会话没有关联购物记录，可以继续咨询。');
      }
      setEnteredProduct(storefront?.products?.[productRef] || null);
      setPrefs(savedPrefs);
      setVisit(purchase);

      const url = new URL(location.href);
      url.searchParams.set('c', id);
      history.replaceState(null, '', url);
      setCurrent(state);
      setEvents(rows);
      setCid(id);
      setLoading(false);
      stream = new EventSource(path + '/events?after_seq=' + after);
      stream.onopen = () => { if (alive) setOnline(true); };
      stream.onerror = () => { if (alive) setOnline(false); };
      let refreshing = false, refreshAgain = false;
      async function refresh() {
        if (refreshing) { refreshAgain = true; return; }
        refreshing = true;
        try {
          do {
            refreshAgain = false;
            const [update,purchase]=await Promise.all([snapshot(),readPurchase()]);
            if (alive) {setCurrent(prev => update.seq >= prev.seq ? update : prev);if(purchase)setVisit(old=>old?.order_ref && !purchase.order_ref?old:purchase);}
          } while (alive && refreshAgain);
        } catch (e) {
          if (alive) setError(e.message);
        } finally {
          refreshing = false;
        }
      }
      function acceptRows(batch) {
        if (!alive) return;
        const fresh = batch.filter(row=>row.seq>after);
        if (!fresh.length) return;
        after = fresh.at(-1).seq;
        setEvents(prev => [...prev, ...fresh]);
        setWatchKey(key => fresh.some(row=>row.completed_request_key===key) ? null : key);
        refresh();
      }
      stream.onmessage = event => acceptRows([JSON.parse(event.data)]);
      syncMessages.current = async () => {
        // The turn may be complete before its event stream has delivered the reply.
        let page;
        do {
          page = await api(path+'/messages?after_seq='+after);
          if (!alive) return;
          acceptRows(page.events);
        } while (page.events.length===100);
      };
    }
    readRecent();
    load().catch(e => { if (alive) { setError(e.message); setLoading(false); } });
    return () => { alive = false; syncMessages.current=null; stream?.close(); };
  }, [actor, requestedId]);
  useEffect(()=>{
    if(!loading&&linkedCase){
      document.querySelectorAll('[data-case-id="'+CSS.escape(linkedCase)+'"]').item(
        document.querySelectorAll('[data-case-id="'+CSS.escape(linkedCase)+'"]').length-1)?.scrollIntoView({block:'nearest'});
    }
  },[loading,linkedCase]);
  useEffect(() => {
    const log=end.current?.closest('.log');
    if(log)log.scrollTop=0;
  }, [events,current?.seq]);

  useEffect(()=>{
    const waiting=keyboardStep.current;
    if(!waiting || !canSend || waiting.cid!==cid)return;
    const reply=events.find(e=>e.seq>waiting.seq && e.case_id===waiting.caseId && e.role!=='buyer');
    if(!reply)return;
    keyboardStep.current=null;
    if(document.activeElement===document.body || document.activeElement===waiting.trigger){
      document.querySelector('.message[data-event-seq="'+reply.seq+'"]')?.focus({preventScroll:true});
    }
  },[events,canSend,cid]);

  useEffect(()=>{
    if(!watchKey || !cid)return;
    let alive=true,timer,stream;
    const path=base+'/'+cid+'/progress/'+watchKey;
    async function update(r){
        if(!alive)return true;
        setSteps(r.steps);
        if(['completed','failed','superseded'].includes(r.status)){
          setProgressNote('正在同步本轮办理结果…');
          await syncMessages.current?.();
          if(alive)setWatchKey(key=>key===watchKey?null:key);
          return true;
        }
        setProgressNote(r.note);
        return false;
    }
    async function poll(){
      try{if(await update(await api(path)))return;}
      catch(e){if(e.status===404)return;}
      if(alive)timer=setTimeout(poll,1100);
    }
    function fallback(){
      stream?.close();
      if(alive && !timer)timer=setTimeout(poll,0);
    }
    stream=new EventSource(path+'/events');
    stream.addEventListener('progress',event=>{
      update(JSON.parse(event.data)).then(done=>{if(done)stream.close();}).catch(fallback);
    });
    stream.onerror=fallback;
    return ()=>{alive=false;stream.close();clearTimeout(timer);};
  },[cid,watchKey]);

  async function recoverConfirmation(command) {
    const preview = command.preview_id || command.reply_to_preview;
    const conversation = base + '/' + cid;
    try {
      const snapshot = await api(conversation + '/current?view=instances');
      setCurrent(prev => !prev || snapshot.seq >= prev.seq ? snapshot : prev);
      const state = snapshot.cases.find(item => item.id === command.case_id)?.state;
      if (state?.refund_preview?.id === preview) {
        return '尚未查到这份申请的登记记录。核对退款金额后，可以再次点击「确认申请」。';
      }
      if (state?.operation_id) {
        const info = await api(conversation + '/tools/get_after_sale', {operation_id:state.operation_id});
        if (info.preview_id === preview) {
          setSale(info);
          pending.current = null;
          return '已核对，这份退款申请已登记。请在「当前售后申请」查看操作号和资金进度。';
        }
      }
    } catch {
      // A second network failure leaves the outcome unknown.
    }
    return '确认回执未送达。请在网络恢复后刷新本单，核对当前售后申请。';
  }

  async function send(command, {fromDraft = false, endpoint = command.action ? '/actions' : '/messages'} = {}) {
    if (!canSend || inFlight.current) return;
    const trigger=document.activeElement;
    if(command.case_id && trigger?.matches('.action-choice:focus-visible')){
      keyboardStep.current={trigger,cid,caseId:command.case_id,seq:events.at(-1)?.seq||0};
    }
    inFlight.current = true;
    setBusy(true);
    setError('');
    if (fromDraft && /^确认(?:提交|按刚才的方案)?(?:退款)?申请[。！!]?$/.test(command.text) && active?.state.refund_preview) {
      command = {...command, case_id: active.id, reply_to_preview: active.state.refund_preview.id, expected_version: active.version};
    }
    if(fromDraft && questionProduct && command.text){
      command={...command,text:questionProduct+'，'+command.text};
    }else if(fromDraft && !events.length && command.text && (linkedOrder || enteredProduct)){
      command={...command,text:(linkedOrder?'订单 '+orderContext:enteredProduct.title)+'，'+command.text};
    }
    const fingerprint = JSON.stringify([endpoint, command]);
    if (pending.current?.fingerprint !== fingerprint) {
      pending.current = {fingerprint, id: crypto.randomUUID()};
    }
    try {
      if(endpoint==='/messages'){setSteps([]);setProgressNote('');setWatchKey(pending.current.id);}
      await api(base + '/' + cid + endpoint,
        {...command, client_event_id: pending.current.id});
      pending.current = null;
      if (fromDraft){setDraft(value => value===draft ? '' : value);setQuestionProduct('');}
      setPanelOpen(false);
    } catch (e) {
      keyboardStep.current=null;
      setWatchKey(null);
      if (e.status && e.status < 500) pending.current = null;
      if ((!e.status || e.status>=500) && (command.action==='confirm_refund' || command.reply_to_preview)) {
        setError(await recoverConfirmation(command));
      } else {
        setError(!e.status || e.status>=500 ? '与客服的连接暂时中断，输入已保留。可以重新发送同一条消息，系统会核对已有办理记录。' : e.message);
      }
      if (e.status === 409) {
        try {
          const snapshot = await api(base + '/' + cid + '/current?view=instances');
          setCurrent(prev => snapshot.seq >= prev.seq ? snapshot : prev);
        } catch (refreshError) { setError(refreshError.message); }
      }
    } finally {
      setBusy(false);
      if(endpoint!=='/messages')setWatchKey(null);
      inFlight.current = false;
    }
  }
  const resume = id => {
    const item = cases.find(c=>c.id===id);
    if (item?.owner === 'bot' && item.state.use_guide && !['done','handoff'].includes(item.state.use_guide.stage))
      return send({action:'resume_guide',case_id:id,expected_version:item.version});
    return send({text:'继续此事项',case_id:id});
  };
  async function savePreference(field, value) {
    setSavingPrefs(true);
    try { setPrefs(await api('/v1/buyer/preferences', {...prefs, [field]:value})); }
    catch (e) {setError(e.message);}
    finally {setSavingPrefs(false);}
  }
  const changeCase = (item, action) => send({action, expected_version: item.version},
    {endpoint: '/cases/' + item.id + '/lifecycle'});
  const latest = events.at(-1);
  const lastPlan=events.findLast(e=>e.display_plan);
  let finderRow;
  const finderContexts=new Map();
  for(const row of events){
    if(row.finder)finderRow=row;
    if(finderRow && (row.finder || row.product_previews || row.decision?.items))finderContexts.set(row.seq,finderRow.finder);
  }
  async function readAfterSale(operation = active?.state.operation_id) {
    try {
      const info = await api(base + '/' + cid + '/tools/get_after_sale', {operation_id: operation});
      setSale(info);
    } catch (e) { setError(e.message); }
  }
  const fitResult=orderMode && !visit?.order_ref && events.findLast(row=>
    row.ui?.preset==='variant_compare'||row.body_fits?.[visit?.product]);
  const correctedAnswers=new Set(events.filter(e=>e.corrects_seq).map(e=>e.corrects_seq));
  const refundDecisions = new Map(events.filter(e => e.refund_decision && e.preview_id)
    .map(e => [e.preview_id, e.refund_decision]));
  const reads=fitResult?.flow_trace?.reads;
  const measured=Array.isArray(reads) && reads.find(r=>r?.args?.target_size)?.args;
  const bodyMatch=fitResult?.body_fits?.[visit?.product];
  const suggested=Array.isArray(bodyMatch?.matches) && bodyMatch.matches.length===1 ? {sku:bodyMatch.sku,size:bodyMatch.matches[0]} :
    measured && Array.isArray(fitResult.evidence) && fitResult.evidence.find(s=>s?.sku===measured.sku && s.size===measured.target_size);
  const guideTitle = actorShop === 'apparel' ? '衣物洗护指导' : '便携充电宝使用排查';
  const guideAvailable = !lastPlan && (!finderRow || orderMode) && (!orderMode || (visit && ['regular','collab','power'].includes(visit.product)));
  const RailTools = orderMode ? 'details' : 'div';
  return <main className={'buyer-layout'+(orderMode?' guided':'')} data-mobile={mobilePanel}>
    {orderMode&&<div className="mobile-panels" aria-label="订单服务视图">{[['order','商品与订单'],['chat','客服对话']].map(([id,title])=><button key={id} aria-pressed={mobilePanel===id} onClick={()=>setMobilePanel(id)}>{title}</button>)}</div>}
    <aside className="buyer-rail">
      {visit && <OrderPanel api={api} visit={visit} products={visit.products} suggested={suggested} onUpdate={v=>setVisit(old=>({...old,...v}))} send={command=>{setMobilePanel('chat');return send(command);}} busy={!canSend} saving={checkoutBusy} setSaving={setCheckoutBusy}/>}
      <RailTools className="buyer-tools">{orderMode ? <summary>会话事项与接待设置</summary> : <div className="brand"><MessageCircle size={21}/> 咨询工作区</div>}
      <button type="button" className="panel-toggle" aria-expanded={panelOpen} aria-controls="case-panel"
        onClick={() => setPanelOpen(v => !v)}>会话与事项{cases.length ? '（' + cases.length + '）' : ''}<span aria-hidden="true">{panelOpen ? '▴' : '▾'}</span></button>
      <div id="case-panel" className={'panel' + (panelOpen ? ' expanded' : '')}>
        <details className="preferences"><summary>我的接待偏好</summary>
          <label>答复布局<select value={prefs.layout} disabled={savingPrefs || !canSend} onChange={e=>savePreference('layout',e.target.value)}>
            <option value="merchant">采用店铺布局</option><option value="table">表格对照</option><option value="list">逐项阅读</option><option value="text">文字答复</option>
          </select></label>
          <label>新事项办理偏好<select value={prefs.service_mode} disabled={savingPrefs || !canSend} onChange={e=>savePreference('service_mode',e.target.value)}>
            <option value="merchant">采用店铺流程</option><option value="guided">先确认对象</option><option value="direct">已知对象直接查询</option>
          </select></label><small>支持此偏好的店铺流程会在新事项中使用。</small>
        </details>
        <section className="history-picker">
          <label>历史会话<select value={cid} disabled={!actor || locked} onFocus={readRecent}
            onChange={e => { if (e.target.value) open(e.target.value); }}>
            {!cid && <option value="">选择历史会话</option>}
            {cid && !recent.some(row => row.id === cid) && <option value={cid}>当前会话</option>}
            {recent.map(row => <option key={row.id} value={row.id}>
              {row.id === cid ? '当前 · ' : ''}{row.goal || '会话'} · {row.id.slice(0, 8)}</option>)}
          </select></label>
          <button className="new" disabled={!actor || locked || loading} onClick={() => open(null)}>新建会话</button>
        </section>
        <section><h2>会话事项</h2>
          {cases.map(item => <div className="case-entry" key={item.id}><button className={'case' + (item.id === active?.id ? ' active' : '')}
            disabled={!canSend || item.phase === 'resolved'} aria-current={item.id === active?.id ? 'true' : undefined}
            onClick={() => resume(item.id)}>
            <span className="case-meta">{kinds[item.kind] || '事项'} · {caseStatus(item)}{item.id === active?.id && ' · 当前'}</span>
            <strong>{caseTitle(item)}</strong>{item.pending_question && <span>待确认 · {item.pending_question}</span>}
          </button>
            {item.ticket_ref && <small>工单 {item.ticket_ref}</small>}
            {(actor?.buyer !== 'guest' || item.ticket_ref) && <div className="case-actions">
              {item.phase === 'resolved' ? <button disabled={!canSend} onClick={() => changeCase(item, 'reopen')}>重新办理</button> :
                item.owner === 'bot' && <>
                  <button disabled={!canSend} onClick={() => changeCase(item, 'resolve')}>标为已解决</button>
                  <details className="case-more"><summary>更多帮助</summary>
                    <button disabled={!canSend} onClick={() => changeCase(item, 'handoff')}>转人工</button>
                  </details>
                </>}
            </div>}
          </div>)}
          {!cases.length && <p>{loading ? '正在读取事项…' : '开始咨询后，事项会显示在这里。'}</p>}
        </section>
        {actor && <TicketLookup api={api} key={active?.ticket_ref || cid} initialRef={active?.ticket_ref} onOpen={open}/>}
      </div>
      </RailTools>
    </aside>
    <article>
      <header className="conversation-head"><span className="store-avatar" aria-hidden="true">{actorShop==='apparel'?'岚':'数'}</span><div><small>买家服务台</small><h1>{shops[actorShop]}</h1>
        {active && <div className="active-context">当前事项 · {caseTitle(active)} · {visit?.refunds.some(r=>r.id===active.state.operation_id && r.funds==='completed')?'已退款到账':caseStatus(active)}</div>}</div>
        <span className={'connection' + (online ? ' online' : '')}>{online ? '已连接' : loading || authBusy ? '正在载入' : cid ? '正在重连' : '未连接'}</span>
      </header>
      {guideAvailable && <details className="guide-entry" open={new URLSearchParams(location.search).get('guide') === '1' || undefined}>
        <summary><BookOpen size={16}/><strong>{guideTitle}</strong><ChevronDown size={15}/></summary><div>
          <button disabled={!canSend} onClick={e=>{e.currentTarget.closest('details').open=false;send({action:'start_guide'});}}><Sparkles size={15}/>开始使用指导</button>
          <button disabled={!canSend} onClick={e=>{e.currentTarget.closest('details').open=false;send({action:'start_guide',temporary:true});}}>替别人查一次</button>
        </div></details>}
      {live && <div className="shipment">
        <div><strong>{live.package ? '当前包裹 · ' + live.package : live.packages?.length ? '该商品分包发货' : '包裹信息'}</strong>
          <span>{live.order_ref} · {live.label}</span>
          {live.packages?.length ? live.packages.map(p => <span key={p.package}>
            {live.packages.length > 1 && p.package + ' · '}{p.status}{p.quantity != null && ' · ' + p.quantity + ' 件'} · 最近扫描 {p.scanned_at}
            {p.estimated_at && ' · 承运商预计 ' + p.estimated_at.arrival_at}
            {p.promised_at && ' · 商家承诺 ' + p.promised_at.arrival_at}</span>)
            : <span>{live.status || (live.link_status === 'unshipped' ? '尚未发货' : '包裹关联待核实')}</span>}</div>
        <button disabled={!canSend} onClick={() => send({text: '再查这个包裹的物流', case_id: active.id})}>更新物流</button>
      </div>}
      {active?.kind === 'refund' && active.state.operation_id && <section className="shipment" aria-label="当前售后申请">
        <div><strong>本次售后申请</strong><span>操作号 {active.state.operation_id}</span>
          {sale?.operation_id === active.state.operation_id && <details><summary>售后查询明细</summary><span>{sale.text}</span></details>}</div>
        <button type="button" onClick={()=>readAfterSale()}>查询售后进度</button>
      </section>}
      <div className="log" role="log" aria-live="polite"><div className="log-content">
        {!events.length && <div className="welcome"><span className="welcome-icon">{enteredProduct?<img src={enteredProduct.image} alt={enteredProduct.title} style={{width:54,height:54,borderRadius:12}}/>:<ShoppingBag size={28}/>}</span><h2>{loading ? '正在读取会话…' : '有什么可以帮你？'}</h2>
          {!loading && <p>{linkedOrder?'订单 '+orderContext:enteredProduct?'关于'+enteredProduct.title:orderMode?'商品规格、物流与售后都可以在这里咨询。':'商品或订单有疑问，可以直接告诉店员。'}</p>}
          {!loading && <div className="welcome-choices">{(linkedParcel?['查看完整物流路线','只跟进这个包裹']:linkedOrder?['我想退货，应该怎么办？','我急用，请查包裹路线']:(enteredProduct?[enteredProduct.question,'我想了解店铺的退换货政策']:['帮我推荐适合通勤的商品','我想了解店铺的退换货政策'])).map((label,i)=><button key={label} disabled={!canSend} onClick={()=>send({text:(linkedOrder?orderContext+' ':enteredProduct?enteredProduct.title+'，':'')+label})}>{i?<ReceiptText size={18}/>:linkedParcel||linkedOrder?<Truck size={18}/>:<ShoppingBag size={18}/>}<span>{label}</span><ArrowRight size={14}/></button>)}</div>}
          {!loading && linkedOrder && <button disabled={!canSend} onClick={()=>send({text:'查订单 '+orderContext+' 的物流路线'})}>查询这笔订单的物流</button>}</div>}
        {events.map((row,index) => {
          const item = cases.find(c => c.id === row.case_id);
          const validSurface = item && item.version === row.version &&
            item.state.surface?.ref === row.surface?.ref && item.owner === 'bot' && item.phase !== 'resolved';
          const authors = {buyer: '我', agent: shops[actorShop] + '客服', human: '人工客服', notice: '服务通知'};
          const currentCard = row.refund_preview?.id && !refundDecisions.has(row.refund_preview.id)
            && item?.state.refund_preview?.id === row.refund_preview.id;
          const validChoice = Boolean(item?.version === row.version || currentCard) && item?.owner === 'bot' && item?.phase !== 'resolved'
            && (!row.ui?.surface_ref || row.ui.surface_ref === item?.state.flow_wait?.surface_ref)
            && (!row.surface || validSurface)
            && (!row.refund_preview || currentCard);
          return <div tabIndex={-1} data-event-seq={row.seq} data-case-id={row.case_id} key={row.seq} className={'message ' + row.role}>
            <small>{['customer_llm','finder_llm'].includes(row.author) ? shops[actorShop] + ' AI 客服' : authors[row.role] || '客服'}{item && ' · ' + (item.goal || kinds[item.kind] || '事项')}</small>
            <div className="bubble"><MessageBoundary seq={row.seq} text={typeof row.text==='string'?row.text:''}>
              <MessageContent {...{row,nextReply:events[index+1],layout:prefs.layout,corrected:correctedAnswers.has(row.seq),
                cid,canSend,validChoice,validSurface,currentCard,item,send,refundDecisions,visit,setError,latest,cases,resume,finderRow,lastPlan,finderContext:finderContexts.get(row.seq),buyerQuestion:events[index-1]?.role==='buyer'?events[index-1].text:'',askProduct}}/>
            </MessageBoundary>{row.role==='agent'&&<ReplyFeedback key={cid+':'+row.seq} row={row} cid={cid}/>}</div>
          </div>;
        })}<div ref={end}/></div></div>
      <footer>{watchKey&&<div role="status"><WorkSteps steps={steps} live note={progressNote}/></div>}<CaseFiles api={api} item={active}/>{(error || authError) && <p role="alert">{authError || error}</p>}
        {finderRow && latest?.seq!==finderRow.seq && !visit?.order_ref && <button type="button" className="return-shortlist"
          onClick={()=>{const card=document.querySelector('[data-event-seq="'+finderRow.seq+'"] .finder-chat');card?.scrollIntoView({block:'start'});card?.querySelector('button')?.focus({preventScroll:true});}}>
          查看当前选购清单 · {finderRow.finder.purpose}</button>}
        {questionProduct&&<div className="question-product">正在问 · {questionProduct}<button aria-label="取消指定商品" onClick={()=>setQuestionProduct('')}>×</button></div>}
        <form className="message-composer" onSubmit={e => { e.preventDefault(); if (draft.trim()) send({text: draft.trim()}, {fromDraft: true}); }}>
          <textarea ref={composer} rows={1} aria-label="消息" onKeyDown={e=>{
            if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing&&e.nativeEvent.keyCode!==229){
              e.preventDefault();if(canSend&&draft.trim())e.currentTarget.form.requestSubmit();
            }
          }} disabled={!cid} maxLength={1000} value={draft} onChange={e => setDraft(e.target.value)} placeholder="输入你的问题…"/>
          <button aria-label={busy?'发送中':'发送'} title="发送消息" disabled={!canSend || !draft.trim()}>{busy?<LoaderCircle className="choice-spinner" size={18}/>:<ArrowUp size={19}/>}</button>
        </form>
      </footer>
    </article>
  </main>;
}
const routes = {profile:Profile,decisions:AdvisorDesk,home:BuyerHome,orders:BuyerHome,messages:BuyerHome,merchant:MerchantHome,order:App,operations:OrderOperations,buyer:App,desk:Desk,releases:ReleaseDesk,knowledge:KnowledgeDesk};
const requestedPage = new URLSearchParams(location.search).get('view') || (initialId() ? 'buyer' : 'home');
const page = Object.hasOwn(routes,requestedPage) ? requestedPage : 'home';
const Page = routes[page];
document.title = ({merchant:'商户工作台',operations:'订单与售后',desk:'服务工单',knowledge:'知识库',releases:'接待策略',orders:'我的订单',messages:'消息记录',order:'订单服务',buyer:'店铺客服'}[page] || '服务中心')+' · 织答';
const merchantSide=['merchant','desk','operations','knowledge','releases','decisions'].includes(page);
createRoot(document.getElementById('root')).render(<Access api={api} merchant={merchantSide}>{(account,switchIdentity)=><><PortalNav page={page} account={account} switchIdentity={switchIdentity}/><Page api={api} page={page} account={account}/></>}</Access>);
