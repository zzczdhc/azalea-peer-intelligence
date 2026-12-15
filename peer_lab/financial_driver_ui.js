'use strict';
window.FinancialDrivers=(()=>{
  const el=id=>document.getElementById(id);
  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fits={direct:'Business match',partial:'Partial / adjacent match',unconfirmed:'Business match not established'};
  const allocations={separate_business_figures:'Business figure disclosed',qualitative_link_only:'Narrative link; no separate business figure',company_figures_only:'Company-wide figures only',not_established:'Attribution not established'};
  const relations={direct:'Question-related',partial:'Partly related',context:'Company-wide context'};
  let jobId='',finance=null,state=null,timer=null,sequence=0,topic='growth';
  function citations(refs){
    return `<details class="driver-evidence"><summary>Read filing evidence · ${refs.length} ${refs.length===1?'passage':'passages'}</summary>${refs.map(ref=>`<blockquote>${escape(ref.text)}</blockquote><a href="${escape(ref.source_url)}" target="_blank" rel="noopener">${ref.section==='mda'?'Management discussion':'Business disclosure'} · Open original passage ↗</a>`).join('')}</details>`;
  }
  function driver(item){
    return `<div class="driver-item"><span class="driver-relation relation-${escape(item.relation)}">${relations[item.relation]}</span><p>${escape(item.text)}</p>${citations(item.citations)}</div>`;
  }
  function render(){
    if(!finance||!state)return;
    el('finance-drivers').hidden=false;
    el('driver-question').textContent=state.question||el('asked-question').textContent;
    el('driver-topic').value=topic;
    el('driver-start').hidden=state.state==='complete';
    el('driver-start').disabled=state.state==='running';
    el('driver-start').textContent=state.state==='running'?'Reading filings…':state.state==='failed'?'Retry incomplete analyses':'Analyze filing drivers';
    el('driver-status').textContent=state.state==='running'?`Reading company filings · ${state.completed} / ${state.total} assessed. Completed company results appear below.`:state.state==='failed'?state.error||'Some company assessments are incomplete.':state.state==='not_started'?'Read the target and accepted peers once for this question; completed analyses are cached.':`Source-based assessments for ${state.completed} companies. Only the currently selected financial peers appear below.`;
    const selected=new Set(finance.selected_peers),target=finance.target.gvkey;
    const opened=new Set([...el('driver-companies').querySelectorAll('[data-driver-company][open]')].map(e=>Number(e.dataset.driverCompany)));
    el('driver-companies').innerHTML=state.companies.filter(row=>row.company.gvkey===target||selected.has(row.company.gvkey)).map(row=>{
      const c=row.company,a=row.assessment,isTarget=c.gvkey===target;
      if(row.status!=='ready')return `<article class="driver-company driver-error"><strong>${escape(c.ticker||c.name)}</strong><p>${escape(row.error)}</p></article>`;
      const section=a.topics[topic],linked=section.drivers.filter(d=>d.relation!=='context'),context=section.drivers.filter(d=>d.relation==='context');
      return `<details class="driver-company ${isTarget?'driver-target':''}" data-driver-company="${c.gvkey}" ${isTarget||opened.has(c.gvkey)?'open':''}><summary><span><strong>${escape(c.ticker||c.name)}</strong>${isTarget?' · Target':''}</span><span class="driver-fit fit-${escape(a.business_scope.match)}">${fits[a.business_scope.match]}</span></summary><div class="driver-company-body"><p class="driver-allocation">${allocations[section.allocation]}</p>${linked.length?linked.map(driver).join(''):'<p class="driver-no-link">The retrieved passages do not establish a driver attributable to the requested business.</p>'}${section.limitation?`<p class="driver-limit">${escape(section.limitation)}</p>`:''}${context.length?`<details class="driver-context"><summary>Company-wide context · not allocated to this business</summary>${context.map(driver).join('')}</details>`:''}<details class="driver-business"><summary>Check business scope</summary><p>${escape(a.business_scope.explanation)}</p>${a.business_scope.citations.length?citations(a.business_scope.citations):''}</details>${a.validation_warnings.length?'<p class="driver-limit">Some unsupported or uncited claims were removed during validation.</p>':''}</div></details>`;
    }).join('');
  }
  async function refresh(start=false){
    const id=jobId,token=++sequence;
    clearTimeout(timer);
    el('finance-drivers').hidden=false;
    if(!state)el('driver-status').textContent='Checking for saved question-specific analysis…';
    if(start){el('driver-start').disabled=true;el('driver-status').textContent='Preparing filing passages for this question…';}
    try{
      const response=await fetch(`/api/jobs/${id}/drivers`,start?{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}:undefined);
      const next=await response.json();
      if(token!==sequence||id!==jobId)return;
      if(!response.ok)throw new Error(next.error||'Unable to read filing drivers.');
      state=next;render();
      window.dispatchEvent(new CustomEvent('financial-drivers-updated',{detail:{job_id:id,revision:`${state.key||''}:${state.completed||0}:${state.state}`}}));
      if(state.state==='running')timer=setTimeout(()=>refresh(),2000);
    }catch(error){
      if(token!==sequence||id!==jobId)return;
      el('driver-start').hidden=false;el('driver-start').disabled=false;
      el('driver-status').textContent=error.message;
    }
  }
  function setMetric(metric){
    const next=['revenue_growth','adjusted_growth'].includes(metric)?'growth':metric==='cash_flow_margin'?'cash_flow':['gross_margin','operating_margin','net_margin','rd_ratio','sales_ratio'].includes(metric)?'profitability':topic;
    if(next!==topic){topic=next;render();}
  }
  function reset(){clearTimeout(timer);++sequence;jobId='';finance=null;state=null;el('finance-drivers').hidden=true;el('driver-companies').innerHTML='';}
  function sync(id,financials,metric){
    if(id!==jobId){reset();jobId=id;finance=financials;setMetric(metric);refresh();}
    else{finance=financials;setMetric(metric);render();}
  }
  el('driver-start').onclick=()=>refresh(true);
  el('driver-topic').onchange=()=>{topic=el('driver-topic').value;render();};
  return {sync,setMetric,reset};
})();
