'use strict';
window.MarginHistory=(()=>{
  const el=id=>document.getElementById(id);
  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let evidenceJob;

  const precisePercent=value=>`${(value*100).toFixed(2).replace('-', '−')}%`;
  const pp=value=>`${value<0?'−':value>0?'+':''}${(Math.abs(value)*100).toFixed(2)} pp`;

  function changeTable(rows, years){
    const filing=record=>`<a href="${escape(record.source_url)}" target="_blank" rel="noopener" title="Filed ${escape(record.filed)}">${precisePercent(record.margin)} ↗</a>`;
    return `<thead><tr><th scope="col">Company</th>${years.map(y=>`<th scope="col">FY${y}</th>`).join('')}<th scope="col">Change</th></tr></thead><tbody>${rows.map(row=>`<tr><th scope="row">${escape(row.ticker)}</th><td>${filing(row.start)}</td><td>${filing(row.end)}</td><td>${pp(row.change)}</td></tr>`).join('')}</tbody>`;
  }

  function renderChange(comparison){
    const {target,d4,sic3,years}=comparison;
    const covered=group=>`${group.count} of ${group.eligible_count} with both years`;
    const benchmarks=[['D4 peer median',d4,'d4'],[`SIC ${sic3.code} median`,sic3,'sic']];
    const rows=[['MU',target,'mu'],...benchmarks];
    const available=rows.filter(([,row])=>Number.isFinite(row.change));
    const changes=available.map(([,row])=>row.change);
    const low=Math.min(0,...changes),high=Math.max(0,...changes);
    const span=high-low||1;
    const zero=-100*low/span;
    el('margin-change-chart').innerHTML=rows.map(([label,row,style])=>{
      const description=style==='mu'?`${precisePercent(row.start.margin)} → ${precisePercent(row.end.margin)}`:covered(row);
      const hasChange=Number.isFinite(row.change);
      const width=hasChange?100*Math.abs(row.change)/span:0;
      const start=row.change<0?zero-width:zero;
      return `<div class="margin-change-row"><div><strong>${escape(label)}</strong><small>${description}</small></div><div class="margin-change-track" aria-hidden="true"><i class="margin-change-zero" style="left:${zero}%"></i>${hasChange?`<i class="margin-change-bar ${style}" style="left:${start}%;width:${width}%"></i>`:''}</div><b>${hasChange?pp(row.change):'—'}</b></div>`;
    }).join('');
    el('margin-change-gaps').innerHTML=benchmarks.filter(([,group])=>Number.isFinite(group.extra_decline)).map(([label,group])=>{
      const amount=`${(Math.abs(group.extra_decline)*100).toFixed(2)} pp`;
      const relation=group.extra_decline>0?'more':group.extra_decline<0?'less':'';
      const reading=relation?`MU fell ${relation} than the ${label}`:`MU matched the ${label}`;
      return `<div><strong>${amount}</strong><span>${escape(reading)}</span></div>`;
    }).join('');
    const paired=new Set(d4.rows.map(row=>String(row.gvkey)));
    for(const note of el('margin-change').querySelectorAll('[data-margin-peer]'))note.hidden=!paired.has(note.dataset.marginPeer);
    el('margin-shared-drivers').hidden=!el('margin-shared-drivers').querySelector('[data-margin-peer]:not([hidden])');
    el('margin-change-d4').innerHTML=changeTable([target,...d4.rows],years);
    el('margin-change-sic-detail').hidden=!sic3.count;
    el('margin-change-sic-summary').textContent=`SIC ${sic3.code} · ${sic3.count} paired companies`;
    el('margin-change-sic').innerHTML=changeTable(sic3.rows,years);
  }

  function renderEvidence(result){
    const findings=result?.findings||[];
    const model=result?.provider==='openai'?'The OpenAI model':'The local model';
    el('margin-evidence-start').hidden=findings.length>0;
    el('margin-evidence-start').disabled=false;
    el('margin-evidence-status').textContent=findings.length
      ?`${model} selected these original sentences from Micron’s FY2023 10-K.`
      :result?`${model} found no matching sentences.`:'';
    el('margin-evidence-findings').innerHTML=findings.map(row=>
      `<p>${escape(row.excerpt)} <a href="${escape(row.source_url)}" target="_blank" rel="noopener">Read in filing context ↗</a></p>`).join('');
  }

  el('margin-evidence-start').onclick=async()=>{
    const id=evidenceJob;
    el('margin-evidence-start').disabled=true;
    el('margin-evidence-status').textContent='Looking for relevant passages in Micron’s 10-K…';
    try{
      const response=await fetch(`/api/jobs/${id}/margin-evidence`,{method:'POST'});
      const result=await response.json();
      if(id!==evidenceJob)return;
      if(!response.ok)throw new Error(result.error);
      renderEvidence(result);
    }catch(error){
      if(id!==evidenceJob)return;
      el('margin-evidence-start').disabled=false;
      el('margin-evidence-status').textContent=error.message||'The filing lookup could not be completed.';
    }
  };

  function render(data){
    const change=data.operating_margin_change;
    el('margin-change').hidden=!change;
    if(change){
      renderChange(change);
      if(evidenceJob!==data.job_id||change.model_evidence)renderEvidence(change.model_evidence);
    }
    evidenceJob=change?data.job_id:null;
  }

  return {render};
})();
