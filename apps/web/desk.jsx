import {CaseFiles} from './case-files';
import {DecisionCard} from './advisor';
import React, {useState,useEffect} from 'react';
import './desk.css';

const shops = {apparel:'青岚服饰',electronics:'数码配件店'};
const agents = {'agent-1':'一线坐席 A','agent-2':'一线坐席 B',specialist:'争议专席',supervisor:'主管'};
const time = value => value ? new Date(value).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai',hour12:false}) : '历史时间未知';
const same = (x,y) => x?.agent === y.agent && x?.merchant === y.merchant;

export function TicketLookup({api, initialRef='', onOpen}) {
  const [ref,setRef] = useState(initialRef);
  const [data,setData] = useState(null);
  const [error,setError] = useState('');
  const [busy,setBusy] = useState(false);
  async function read(e) {
    e.preventDefault(); setData(null); setError(''); setBusy(true);
    try { setData(await api('/v1/tickets/'+encodeURIComponent(ref.trim()))); }
    catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  return <section className="ticket-lookup"><h2>查询工单进度</h2>
    <form onSubmit={read}><input aria-label="工单号或升级编号" placeholder="工单号或升级编号" value={ref} onChange={e=>{setRef(e.target.value);setData(null);}}/>
      <button disabled={!ref.trim() || busy}>查询</button></form>
    {error && <p role="alert">{error}</p>}
    {data && <div><strong>{data.ref} · {data.status}</strong>
      <p>{data.queue}队列 · {data.next_step}<br/>{data.service_hours}</p>
      {data.escalation_ref && <p>升级编号 {data.escalation_ref}</p>}
      {data.last_reply && <p>最近答复 · {data.last_reply.text}</p>}
      {data.result && <p>处理结果 · {data.result}</p>}
      <button onClick={()=>onOpen(data.conversation_id)}>打开原会话</button></div>}
  </section>;
}

function Evidence({ticket, item}) {
  const e=ticket.evidence;
  const carrier=e.carrier_evidence;
  const target=e.complaint_target;
  return <section><h2>交接证据</h2>
    {e.return_checks?.map(c=><details key={c.step}><summary>{c.title} · {c.conclusion}</summary>{c.details.map((d,i)=><p key={i}>{d}</p>)}</details>)}
    <dl><dt>买家原话</dt><dd>{e.statement ? '「'+e.statement.text+'」 · 消息 '+e.statement.seq : e.buyer_statement || '见下方事项时间线'}</dd>
    {target && <><dt>核对对象</dt><dd>{[target.order_ref,target.label || target.color,target.line && '商品行 '+target.line,target.package].filter(Boolean).join(' · ')}</dd></>}
    {carrier && <><dt>承运商记录</dt><dd>{carrier.status} · {carrier.scanned_at} · {carrier.source}</dd></>}
    {!carrier && e.shipment && <><dt>物流查询</dt><dd>{[e.shipment.order_ref,e.shipment.package,e.shipment.status,e.shipment.scanned_at].filter(Boolean).join(' · ')}</dd></>}
    {e.operation_id && <><dt>退款核查</dt><dd>{e.operation_id} · {e.reconciliation || '已有关联操作'} {e.checked_at && time(e.checked_at)}</dd></>}
    {e.consultation?.device && <><dt>已核对设备</dt><dd>{[e.consultation.device,e.consultation.cable].filter(Boolean).join(' · ')}</dd></>}
    {e.consultation?.topic_question && <><dt>咨询内容</dt><dd>{e.consultation.topic_question}</dd></>}
    {e.dispute && <><dt>售后争议</dt><dd>{e.dispute.reason || e.dispute.text || ticket.reason}</dd></>}
    <dt>待核实</dt><dd>{e.handoff?.pending || item.pending_question || (item.state.needs_package ? '请核对具体订单和包裹' : ticket.result || '按买家诉求核实并记录处理结果')}</dd></dl>
    {ticket.sources?.map(source=><details key={source.segment_id}><summary>查看原文 · {source.title || source.filename}</summary>
      <p>{source.text}</p>{source.parents?.map((part,i)=><p key={i}>{part.text}</p>)}
      <small>{source.filename} · {source.revision}{source.revoked && ' · 已撤销，保留当时依据'}</small></details>)}
  </section>;
}

export function Desk({api,account}) {
  const [shop]=useState(new URL(location.href).searchParams.get('shop')==='electronics'?'electronics':'apparel');
  const link = new URLSearchParams(location.search);
  const caseLink = link.get('case');
  const agent=account.principal;
  const [identity,setIdentity]=useState(null);
  const [rows,setRows]=useState([]);
  const [detail,setDetail]=useState(null);
  const [draft,setDraft]=useState('');
  const [emptyCase,setEmptyCase]=useState('');
  const [source,setSource]=useState('');
  const [assignee,setAssignee]=useState('agent-1');
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  async function run(fn) {
    setBusy(true); setError('');
    try {await fn();} catch(e){setError(e.message);} finally {setBusy(false);}
  }
  function reset(){setIdentity(null);setDetail(null);setRows([]);setDraft('');setError('');}
  function check(data,who) {
    if (!same(data.identity,who)) { reset(); throw Error('坐席身份已切换，请重新进入工作台。'); }
    return data;
  }
  async function load(who,id) {
    const list=check(await api('/v1/desk/cases'),who);
    setRows(list.cases);
    const selectedId=id || list.cases[0]?.id;
    setDetail(selectedId ? check(await api('/v1/desk/cases/'+encodeURIComponent(selectedId)),who) : null);
  }
  async function login() {
    reset();
    const who={merchant:shop,agent};
    await load(who,caseLink);setIdentity(who);
  }
  useEffect(()=>{run(login);},[]);
  async function change(action,line) {
    const c=detail.case;
    const body={action,expected_version:c.version,client_event_id:crypto.randomUUID()};
    if(action==='replace_item')body.line=line;
    if (['reply','note','correct','resolve','reassign'].includes(action)) body.text=draft.trim();
    if(action==='resolve' && emptyCase===c.id)body.confirmed_empty=true;
    if (action==='correct') body.source_seq=Number(source);
    if (action==='reassign') body.assignee=assignee;
    try {
      await api('/v1/desk/conversations/'+c.conversation_id+'/cases/'+c.id+'/commands',body,
                {'X-Desk-Identity':identity.merchant+'/'+identity.agent});
      setDraft('');
    } finally {await load(identity,c.id);}
  }
  const c=detail?.case;
  const t=detail?.ticket;
  const owned=c?.owner===identity?.agent && c?.phase!=='resolved';
  return <main className="ticket-desk"><aside>
    <a href={'/?view=merchant&shop='+shop}>← 工作概览</a><h1>坐席工作台</h1>
    <strong>{shops[shop]} · {agents[agent]}</strong>
    <button disabled={busy} onClick={()=>run(identity?()=>load(identity,c?.id):login)}>{identity?'刷新队列':'进入工作台'}</button>
    {identity && <section><h2>本店工单 · {rows.length}</h2>{rows.map(r=><button key={r.id} disabled={busy} className={'desk-row '+(r.id===c?.id?'selected':'')}
      onClick={()=>run(async()=>{setDraft('');setDetail(check(await api('/v1/desk/cases/'+r.id),identity));})}><strong>{r.ref} · {r.queue}</strong>
      <small>{r.urgent?'优先 · ':''}{r.phase==='resolved'?'已办结':agents[r.owner] || '待领取'} · {r.wait_seconds==null?'历史等待未知':Math.max(0,Math.floor(r.wait_seconds/60))+' 分钟'}</small></button>)}</section>}
  </aside><article>{error && <p role="alert">{error}</p>}{detail ? <>
    <header><div><small>{shops[shop]} / {t.queue}队列</small><h1>{t.ref}</h1></div><strong>{c.phase==='resolved'?'已办结':agents[c.owner] || '待领取'}</strong></header>
    <p>登记于 {time(t.created_at)} · {t.reason}{t.escalation_ref && ' · '+t.escalation_ref}</p>
    <Evidence ticket={t} item={c}/><CaseFiles api={api} item={c} merchant/>
    {['fit','knowledge'].includes(c.kind) && <a href={'/?view=releases&shop='+shop+'&source_case='+c.id}>在商户改进实验查看此事项</a>}
    <section className="desk-history"><h2>事项时间线</h2><ol>{detail.timeline.map(r=><li key={r.seq} data-role={r.role}><i aria-hidden="true"/><div><small>{({buyer:'买家陈述',agent:'客服答复',human:'坐席答复',notice:'服务通知'})[r.role]}</small><p>{r.text}</p><DecisionCard decision={r.decision}/></div></li>)}</ol></section>
    {detail.notes.length>0 && <section><h2>内部备注</h2>{detail.notes.map(r=><p key={r.version}>{agents[r.actor]} · {r.note}</p>)}</section>}
    {detail.audit.some(r=>r.action==='reassign_reason') && <section><h2>重派记录</h2>{detail.audit.filter(r=>r.action==='reassign_reason').map(r=><p key={r.version}>{time(r.happened_at)} · {r.detail}</p>)}</section>}
    <section id="ticket-actions"><h2>办理</h2>{t.assigned_to && c.owner==='queue' && <p>等待 {agents[t.assigned_to]} 领取</p>}
    {c.owner==='queue' && (!t.assigned_to || t.assigned_to===agent) && <button disabled={busy} onClick={()=>run(()=>change('claim'))}>领取工单</button>}
    {(owned || agent==='supervisor' && c.phase!=='resolved') && <label>答复、处理结果或内部说明<textarea value={draft} maxLength={2000} onChange={e=>setDraft(e.target.value)}/></label>}
    {owned&&c.kind==='complaint'&&c.state.complaint_target?.package&&<label><input type="checkbox" checked={emptyCase===c.id} onChange={e=>setEmptyCase(e.target.checked?c.id:'')}/>经核实该包裹为空包，可免寄回</label>}
    {owned && [['reply','公开答复'],['note','保存内部备注'],['resolve','办结并告知买家']].map(([k,n])=><button key={k} disabled={busy || !draft.trim()} onClick={()=>run(()=>change(k))}>{n}</button>)}
    {t.replacement ? <p>补寄商品行 {t.replacement.line} · {t.replacement.package || '等待仓库发货'}{t.replacement.delivered?' · 已签收':''}</p>
      : owned && t.replacement_options?.map(item=><button key={item.line} disabled={busy}
        onClick={()=>run(()=>change('replace_item',item.line))}>补寄一件 · {item.label}</button>)}
    {owned && <details><summary>纠正交接摘要</summary><label>来源消息<select value={source} onChange={e=>setSource(e.target.value)}>
      <option value="">选择本事项原话或依据</option>{detail.timeline.map(r=><option key={r.seq} value={r.seq}>{r.seq} · {r.text.slice(0,50)}</option>)}
      </select></label><button disabled={busy || !draft.trim() || !detail.timeline.some(r=>r.seq===Number(source))} onClick={()=>run(()=>change('correct'))}>保存摘要纠正</button></details>}
    {agent==='supervisor' && c.phase!=='resolved' && <label>重派给<select value={assignee} onChange={e=>setAssignee(e.target.value)}>{Object.entries(agents).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select><button disabled={busy || !draft.trim()} onClick={()=>run(()=>change('reassign'))}>按说明重派</button></label>}</section>
  </> : <div className="operator-empty"><span className="empty-symbol">✉</span><h2>{identity?'本店队列已清空':caseLink?'接手买家刚提交的工单':'集中处理买家的服务请求'}</h2><p>{identity?'买家发起人工请求后，工单会出现在这里。':caseLink?'已带入店铺和工单，进入后即可查看包裹证据与买家原话。':'正在读取当前账号的工单队列。'}</p>{!identity && <button className="primary" disabled={busy} onClick={()=>run(login)}>{caseLink?'打开这张工单':'查看待办工单'} →</button>}</div>}</article></main>;
}
