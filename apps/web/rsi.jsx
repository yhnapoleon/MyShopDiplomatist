import React, {useEffect, useState} from 'react';

const base='/v1/merchant/rsi';
const label={guided:'已知款，希望先确认',direct:'已知款，希望直接查',ambiguous:'两款都有，尚未选定',
  role:'带尺码的参照款',negative:'已知不兼容',positive:'已知兼容',unknown:'资料缺失'};
const metrics={facts:'事实',sources:'来源',roles:'目标与参照',outcome:'工单与归属',interaction:'交互',product:'商品范围'};
const names=keys=>keys.map(k=>label[k] ?? k).join('、') || '无';
function Trace({row}) {
  return <div>{row.turns.map((t,i)=><div key={i}><strong>第 {i+1} 轮 · {t.input}</strong>
    <p>{t.reply}</p><small>{t.nodes.join(' → ')} · {t.ui}</small>
    {t.reads.map((r,j)=><details key={j}><summary>{r.tool} · {r.status}</summary><pre>{JSON.stringify(r.args,null,2)}</pre></details>)}</div>)}
    <p>经办方 {row.owner} · {row.ticket || '无工单'} {row.queue || ''}</p>
    {row.evidence.map(e=><details key={e.segment_id}><summary>{e.locator} · {e.verified?'原表已核验':'待核验'}</summary>
      <p>修订 {e.revision}</p><pre>{JSON.stringify(e.fields,null,2)}</pre></details>)}
    <p>{Object.entries(row.checks).map(([k,v])=>(v?'✓ ':'× ')+metrics[k]).join('　')}</p></div>;
}

export function RsiDesk({request, data, refresh}) {
  const [index,setIndex]=useState(null), [run,setRun]=useState(null), [selected,setSelected]=useState('S1');
  const [liveRows,setLiveRows]=useState([]),[comparison,setComparison]=useState(null);
  useEffect(()=>{let mounted=true;request('/v1/merchant/customer-traces').then(rows=>{if(mounted)setLiveRows(rows);}).catch(e=>{if(mounted)setError(e.message);});return ()=>{mounted=false;};},[data.merchant]);
  const [source,setSource]=useState(''),[draft,setDraft]=useState(''),[reason,setReason]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  useEffect(()=>{let live=true;request(base).then(async v=>{if(!live)return;setIndex(v);
    const url=new URLSearchParams(location.search);
    const evaluation=url.get('shop')===data.merchant && url.get('evaluation');
    if(evaluation){
      const saved=await request(base+'/'+encodeURIComponent(evaluation));
      if(live)show(saved);
      return;
    }
    const ref=url.get('shop')===data.merchant && url.get('source_case');
    if(ref && v.sources.some(s=>s.id===ref))setSource(ref);
    else if(ref)setError('该工单尚无对应的冻结用例。可另选受控用例运行。');
  }).catch(e=>{if(live)setError(e.message);});
    return ()=>{live=false;};},[data.merchant,data.current.release_id]);
  async function perform(fn){
    setBusy(true);setError('');
    try {await fn();setIndex(await request(base));} catch(e){setError(e.message);} finally{setBusy(false);}
  }
  function show(r){setRun(r);setSelected(r.report.candidates.at(-1)?.id || 'S0');setReason('');}
  const report=run?.report;
  const candidate=report?.candidates.find(c=>c.id===selected);
  const parentRows=candidate?.research_parent==='S1'?report.candidates[0].rows:report?.baseline;
  const exampleKey=candidate?.vs_active.fixed[0] || candidate?.vs_active.lost[0];
  const example=report?.cases.find(item=>item.key===exampleKey);
  return <section id="rsi" className="kb-form rsi"><h2>商户改进实验</h2>
    <h3>真实 AI 接待记录</h3>
    {liveRows.map(r=><details key={r.id}><summary>{r.question}</summary><p>{r.answer}</p>
      <small>{r.model_calls.at(-1)?.model} · {r.model_calls.length} 次模型调用 · {r.model_calls.at(-1)?.request_id}</small>
      {(r.tools||[]).map(t=><details key={t.call_id}><summary>{t.tool}</summary><pre>{JSON.stringify({arguments:t.arguments,result:t.result},null,2)}</pre></details>)}
      {r.replayable&&<button disabled={busy} onClick={()=>perform(async()=>setComparison(await request('/v1/merchant/customer-traces',{turn_id:r.id,draft:draft||null})))}>按原问题配对复测</button>}</details>)}
    {comparison&&<section><h4>只读接待配对结果</h4>{['baseline','candidate'].map(k=><div key={k}><strong>{k==='baseline'?'原事项指引':'当前版或选定草稿'}</strong><p>{comparison[k].reply}</p><small>{comparison[k].calls.length} 次模型调用</small></div>)}</section>}
    <h3>旧规则流程实验</h3><p>点「运行配对评测」，让在用版与候选流程办理同一组买家咨询。对比买家多答了几轮、查到哪些证据，再决定是否采用。</p>
    {error && <p role="alert">{error}</p>}
    {index && <><div className="experiment-inputs"><label>发现案例<select disabled={busy} value={source} onChange={e=>setSource(e.target.value)}>
      <option value="">受控用例 · {index.cases.find(c=>c.split==='discovery').question}</option>
      {index.sources.map(s=><option key={s.id} value={s.id}>店内事项 {s.id.slice(0,8)} · {s.question}</option>)}</select></label>
      <label>候选来源<select disabled={busy} value={draft} onChange={e=>setDraft(e.target.value)}>
        <option value="">根据错例生成，最多两代</option>
        {data.drafts.map(d=><option key={d.id} value={d.id}>{d.title}</option>)}</select></label></div>
      <button className="primary" disabled={busy} onClick={()=>perform(async()=>show(await request(base,{expected_parent:data.current.release_id,
        source_case:source || null,draft:draft || null})))}>{busy?'处理中…':'运行配对评测'}</button>
      {index.runs.length>0 && <label>历史评测<select disabled={busy} value={run?.id || ''} onChange={e=>{
        const id=e.target.value;if(id)perform(async()=>show(await request(base+'/'+id)));}}>
        <option value="">选择记录</option>{index.runs.map(r=><option key={r.id} value={r.id}>{new Date(r.created_at).toLocaleString()} · {r.decision || '已评测'} · {r.id.slice(0,8)}</option>)}</select></label>}</>}
    {report && <><h3 className="experiment-heading">配对结果</h3>
      {candidate && <div className="result-metrics"><div><b>{candidate.vs_active.fixed.length}</b>修复用例</div><div><b>{candidate.vs_active.lost.length}</b>新增退步</div><div><b>{report.episode_count}</b>开发集办理次数</div></div>}
      {example && <div className="example-comparison"><small>同题对照 · {label[example.key] || example.key}</small><h3>{example.question}</h3>
        <div>{[['在用版',report.baseline[exampleKey]],['候选 '+candidate.id,candidate.rows[exampleKey]]].map(([name,row])=><div key={name}><b>{name}</b><span>{row.turns.length} 轮对话</span><p>{row.turns[0]?.reply}</p></div>)}</div></div>}
      <p>{report.budget.model_calls} 次模型调用 · 已验证未见商品族 {report.pilot.unseen_families}/{report.pilot.required}</p>
      {report.suite!=='merchant-consultation-v2' && <p>此记录使用旧版参照款解析。采用候选前请重新运行配对评测。</p>}
      {report.source && <p>来源事项 {report.source.id.slice(0,8)} · 当时首轮 {report.source.first_surface} · {(report.source.nodes || []).join(' → ')}</p>}
      {report.source?.ticket_ref && <p>关联工单 {report.source.ticket_ref} · {report.source.queue} · {report.source.ticket_result || '待办结'}</p>}
      {report.suite==='merchant-consultation-v2' && !report.holdout && report.candidates.some(c=>c.vs_active.eligible) &&
        run.parent_id===data.current.release_id && <button disabled={busy} onClick={()=>perform(async()=>{
          await request(base+'/'+run.id+'/holdout',{});setRun(await request(base+'/'+run.id));
        })}>验证未见商品族</button>}
      {report.holdout && <details><summary>商品族保留集 · {report.holdout.candidate} · {report.holdout.eligible?'通过':'待改进'}</summary>
        <p>评测原表 · {report.holdout.improved.length} 个商品族出现修复 · {report.holdout.comparison.lost.length} 题退步</p>
        {report.holdout.cases.map(s=><details key={s.key}><summary>{s.split==='holdout'?'保留题':'回归题'} · {s.family} · {s.mode} · {s.question}</summary>
          <div className="rsi-traces"><Trace row={report.holdout.baseline[s.key]}/><Trace row={report.holdout.rows[s.key]}/></div></details>)}</details>}
      {!report.candidates.length && <p>当前发现集没有可由流程分支修复的失败。可展开逐题回执。</p>}
      {report.candidates.length>0 && <label>查看候选<select value={selected} onChange={e=>setSelected(e.target.value)}>
        {report.candidates.map(c=><option key={c.id}>{c.id}</option>)}</select></label>}
      {candidate && <><p>生成关系 {candidate.research_parent} → {candidate.id} · 反馈 {candidate.feedback.join('、') || '运营草稿'}</p>
        <p>相对在用版修复 {names(candidate.vs_active.fixed)}；退步 {names(candidate.vs_active.lost)}。</p>
        {candidate.research_parent!=='S0' && <p>相对研究父版修复 {names(candidate.vs_parent.fixed)}，关键分项退步 {candidate.vs_parent.critical.join('、') || '无'}。</p>}
        <details><summary>候选改了哪条分支</summary><pre>{JSON.stringify(candidate.patch,null,2)}</pre></details></>}
      {report.learned_guard && !report.improver_trial && run.parent_id===data.current.release_id &&
        <button disabled={busy} onClick={()=>perform(async()=>{const comparison=await request(base+'/'+run.id+'/improver-trial',{});
          setRun({...run,report:{...report,improver_trial:comparison}});})}>比较改进器 I0 与 I1</button>}
      {report.improver_trial && <details><summary>改进器同预算对照 · L 码新故障</summary>
        {Object.entries(report.improver_trial.methods).map(([key,m])=><p key={key}>{key} · {m.candidates} 个候选 · 修复 {m.comparison.fixed.join('、') || '无'} · 退步 {m.comparison.lost.join('、') || '无'}</p>)}
        <p>同一商品族，更换尺码和起始故障。两种方法使用相同的发现题和三道评测题。</p></details>}
      {report.cases.map(s=>{const row=candidate?.rows[s.key] || report.baseline[s.key];
        const divergence=candidate?.vs_parent.details[s.key].first_divergence;
        return <details key={s.key}><summary>{row.passed?'✓':'×'} {label[s.key]} · {s.question}</summary>
          <p>{s.family} · {s.split} · 预期{ s.kind==='fit'?
            (s.ask?'先选款':'直接查表')+'，目标为'+(s.target==='regular'?'常规款':'联名款'):s.expected}</p>
          {divergence && <p>首次分歧 {divergence[0] || '结束'} → {divergence[1] || '结束'}</p>}
          <div className="rsi-traces">{candidate && <div><h4>父版 {candidate.research_parent}</h4><Trace row={parentRows[s.key]}/></div>}
            <div><h4>{candidate?.id || '在用版 S0'}</h4><Trace row={row}/></div></div></details>;})}
      {run.reviews?.[selected] && <p role="status">候选决定 {run.reviews[selected].action} · {run.reviews[selected].reason}</p>}
      {run.decision?<p role="status">已记录 {run.decision} · {run.reason}</p>:candidate && !run.reviews?.[selected] && <>
        <label>运营决定理由<input value={reason} onChange={e=>setReason(e.target.value)} maxLength={300}/></label>
        {['approve','reject'].map(action=><button key={action} disabled={busy || !reason.trim() ||
          (action==='approve' && (report.suite!=='merchant-consultation-v2' || !candidate.vs_active.eligible || run.parent_id!==data.current.release_id))}
          onClick={()=>perform(async()=>{const r=await request(base+'/'+run.id+'/decision',{action,candidate:selected,reason});
            if(action==='approve')await refresh();setRun(r);})}>{action==='approve'?'批准发布':'驳回所选候选'}</button>)}</>}
    </>}</section>;
}
