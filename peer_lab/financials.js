'use strict';
window.FinancialPanel=(()=>{
  const el=id=>document.getElementById(id);
  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const pending=new Set(['queued','retrieving','reviewing','supplementing']);
  let signature='',jobId='',data=null,requestNumber=0,chartMetric='',selectedPeers,includeOutliers=false,openedPanel;
  const date=value=>/^\d{8}$/.test(String(value))?`${String(value).slice(0,4)}-${String(value).slice(4,6)}-${String(value).slice(6)}`:value||'Unavailable';
  const format=FinancialCharts.format;
  const formatMetric=FinancialCharts.formatMetric;
  function selectionQuery(peers, showOutliers){
    const params=new URLSearchParams();
    if(peers!==undefined)params.set('financial_peers',peers.join(','));
    if(showOutliers)params.set('include_outliers','1');
    return params.size?`?${params}`:'';
  }
  const savedSelection=()=>data?.status==='ready'?selectionQuery(data.selected_peers,data.include_outliers):'';
  const exportUrl=id=>`/api/jobs/${id}/download${id===jobId?savedSelection():''}`;

  const numericValue=(value,metric,gap=false)=>Number.isFinite(value)?formatMetric(value,metric,gap):'';
  const creditOverview='credit-overview';
  const creditValue=group=>`credit:${group}`;
  const chosenGroup=()=>el('finance-group').value;
  function benchmarkGroups(){
    const metrics=FinancialCharts.availableMetrics(data.metrics);
    const byKey=new Map(metrics.map(metric=>[metric.key,metric]));
    return Object.entries(data.credit_groups||{}).map(([name,keys])=>
      [name,keys.map(key=>byKey.get(key)).filter(Boolean)]).filter(([,rows])=>rows.length);
  }

  function groupMetrics(){
    const active=chosenGroup();
    if(active===creditOverview)return benchmarkGroups().flatMap(([,metrics])=>metrics);
    if(active.startsWith('credit:'))return benchmarkGroups().find(([group])=>creditValue(group)===active)?.[1]||[];
    return FinancialCharts.availableMetrics(data.metrics).filter(metric=>metric.group===active);
  }

  function renderGroupPicker(){
    const picker=el('finance-group'),previous=picker.value;
    const categories=benchmarkGroups();
    const options=categories.map(([group])=>new Option(group,creditValue(group)));
    if(options.length)options.unshift(new Option('All seven categories',creditOverview));
    el('finance-credit-groups').replaceChildren(...options);
    const groups=new Set(FinancialCharts.availableMetrics(data.metrics)
      .filter(metric=>metric.group!=='credit').map(metric=>metric.group));
    for(const option of options)groups.add(option.value);
    for(const option of picker.options)option.hidden=option.disabled=!groups.has(option.value);
    if(groups.has(previous))picker.value=previous;
    else if(groups.has(data.preferred_group))picker.value=data.preferred_group;
    else picker.value=options[0]?.value||groups.values().next().value||'';
    el('finance-credit-note').hidden=picker.value!==creditOverview&&!picker.value.startsWith('credit:');
    el('finance-toolbar').hidden=!groups.size;
    el('finance-status').textContent=groups.size?'':'No financial measures were available for this selection.';
  }

  function renderRisk(){
    const risk=data.risk||{},model=risk.model;
    const messages={
      unconfigured:'No prediction model is configured.',
      invalid:'The configured prediction file could not be read or validated.',
      no_matching_predictions:'No predictions match the selected filings.',
    };
    const description=model?`${model.name} ${model.version} · ${model.event} within ${model.horizon_months} months · ${model.population}`:'';
    el('finance-risk-status').textContent=[description,messages[risk.status]].filter(Boolean).join('. ');
    const rows=risk.predictions||[];
    el('finance-risk-results').innerHTML=rows.length?`<div class="finance-table-wrap"><table class="finance-table"><thead><tr><th scope="col">Company</th><th scope="col">As of</th><th scope="col">Predicted probability</th></tr></thead><tbody>${rows.map(row=>`<tr><th scope="row">${escape(row.ticker)}</th><td>${escape(row.as_of)}</td><td>${format(row.probability,'percent')}</td></tr>`).join('')}</tbody></table></div>`:'';
    el('finance-risk-inputs').href=`/api/jobs/${jobId}/risk${savedSelection()}`;
  }

  function companyMetric(company,metric){
    const source=company.availability?.[metric.key];
    const value=company.values[metric.key];
    if(!Number.isFinite(value))return '';
    const derivations=source?.derivations;
    const outlier=metric.outlier_peer_ids?.includes(company.gvkey);
    return formatMetric(value,metric)+(derivations?.length?`<small class="finance-missing-reason" title="${escape(derivations.join(' · '))}">Derived from filing</small>`:'')
      +(outlier?`<small class="finance-outlier-note">${data.include_outliers?'Extreme value':'Extreme value · excluded'}</small>`:'');
  }

  function fieldSource(field){
    const dates=field.prior_period?` (${escape(date(field.prior_period))} and ${escape(date(field.period))})`:'';
    const label=field.matched_statement_label?`<small class="finance-missing-reason">Reported as ${escape(field.matched_statement_label)}</small>`:'';
    const filing=field.source_accession?`<small class="finance-missing-reason">Earlier filing ${escape(field.source_filed)} · ${escape(field.source_accession)}</small>`:'';
    return escape(field.tag)+dates+label+filing;
  }

  function renderCharts(){
    if(data?.status!=='ready')return;
    const metrics=groupMetrics();
    el('finance-chart-panel').hidden=!metrics.length;
    if(!metrics.length){chartMetric='';return;}
    if(!metrics.some(m=>m.key===chartMetric)){
      const available=metrics.find(m=>Number.isFinite(m.target)&&Number.isFinite(m.peer_median))||metrics[0];
      chartMetric=available.key;
    }
    const metric=metrics.find(m=>m.key===chartMetric);
    el('finance-chart-metric').innerHTML=metrics.map(m=>`<option value="${escape(m.key)}">${escape(m.label)}</option>`).join('');
    el('finance-chart-metric').value=chartMetric;
    el('finance-chart-target').textContent=`${data.target.ticker||data.target.name} · FY ended ${date(data.target.period)}`;
    el('finance-legend-target').hidden=!Number.isFinite(metric.target);
    el('finance-legend-peer').hidden=metric.peer_count===0;
    el('finance-legend-median').hidden=!Number.isFinite(metric.peer_median);
    el('finance-chart-median').textContent=`Peer median ${numericValue(metric.peer_median,metric)}`;
    el('finance-bar-chart').innerHTML=FinancialCharts.bars(data,metric);
    const flagged=data.peers.filter(c=>metric.outlier_peer_ids?.includes(c.gvkey));
    const outlierNote=el('finance-chart-outliers');
    outlierNote.hidden=!flagged.length;
    const peerValues=flagged.map(c=>`${c.ticker||c.name} (${numericValue(c.values[metric.key],metric)})`).join(', ');
    outlierNote.textContent=flagged.length?
      `${data.include_outliers?'Included':'Excluded'} extreme values for ${peerValues}. Median with all available values ${numericValue(metric.raw_peer_median,metric)}.`:'';
    el('finance-distributions').innerHTML=FinancialCharts.overview(data,metrics,chartMetric);
    window.FinancialDrivers.setMetric(chartMetric);
  }

  function renderAdjustment(){
    const a=data.target.growth_adjustment;
    el('growth-adjustment').hidden=!['performance',creditValue('Growth')].includes(chosenGroup())||!Number.isFinite(a?.adjusted_growth);
    if(el('growth-adjustment').hidden)return;
    const percent=value=>format(value,'percent');
    el('growth-company').textContent=data.target.ticker||data.target.name;
    el('growth-reported').textContent=percent(a.reported_growth);
    el('growth-share').textContent=percent(a.share_percent/100);
    el('growth-adjusted').textContent=percent(a.adjusted_growth);
    el('growth-change').textContent=format(a.change_pp/100,'percent',true);
    el('growth-adjustment-reason').textContent=a.reason||'';
    el('growth-calculation').textContent=`${percent(a.reported_growth)} × ${percent(a.share_percent/100)} = ${percent(a.adjusted_growth)}`;
    el('growth-adjustment-evidence').hidden=!a.citations?.length;
    el('growth-adjustment-sources').innerHTML=(a.citations||[]).map(q=>`<blockquote>${escape(q.text)}</blockquote><a href="${escape(q.source_url)}" target="_blank" rel="noopener">Open the disclosed percentage ↗</a>`).join('');
  }

  function render(){
    if(!data)return;
    el('finance-status').textContent=data.status==='ready'?'':data.message;
    el('finance-content').hidden=data.status!=='ready';
    if(data.status!=='ready')return;
    const selected=new Set(data.selected_peers),count=selected.size,target=data.target;
    const picker=el('finance-group');
    renderGroupPicker();
    el('finance-scope').textContent=data.scope;
    el('finance-cohort').textContent=`${data.provisional?'Incomplete screening result. ':''}${data.cohort}`;
    el('finance-coverage').textContent=`${count} of ${data.peers.length} displayed candidates included. ${count<3?'Small comparison set; read the available company figures alongside the median. ':''}Coverage is counted separately for each metric.`;
    const metrics=groupMetrics();
    el('finance-include-outliers').checked=includeOutliers;
    el('finance-outlier-option').hidden=!metrics.some(m=>m.outlier_peer_ids?.length);
    const hasMedian=metrics.some(m=>Number.isFinite(m.peer_median));
    const hasGap=metrics.some(m=>Number.isFinite(m.gap));
    el('finance-availability').hidden=picker.value!=='financial_income'||!data.income_basis_note;
    el('finance-availability').textContent=data.income_basis_note||'';
    renderAdjustment();
    renderCharts();
    window.GrossMarginForecast.render(data.reviewed_margin_forecasts??data.gross_margin_forecast);
    window.MarginHistory.render(data);
    el('finance-benchmark').hidden=!metrics.length;
    el('finance-gap-note').hidden=!hasGap;
    const headers=`${hasMedian?'<th scope="col">Peer median</th>':''}${hasGap?'<th scope="col">Gap</th>':''}${hasMedian?'<th scope="col">Peers</th>':''}`;
    const summaryRow=m=>`<tr><th scope="row" title="${escape(m.formula)}">${escape(m.label)}</th><td class="finance-target">${companyMetric(target,m)}</td>${hasMedian?`<td>${numericValue(m.peer_median,m)}</td>`:''}${hasGap?`<td>${numericValue(m.gap,m,true)}</td>`:''}${hasMedian?`<td class="finance-count">${m.peer_count} / ${count}</td>`:''}</tr>`;
    const rows=picker.value===creditOverview?benchmarkGroups().map(([group,groupMetrics])=>
      `<tbody><tr class="finance-group-row"><th colspan="${2+Number(hasMedian)*2+Number(hasGap)}" scope="rowgroup">${escape(group)}</th></tr>${groupMetrics.map(summaryRow).join('')}</tbody>`).join(''):
      `<tbody>${metrics.map(summaryRow).join('')}</tbody>`;
    el('finance-summary-table').innerHTML=`<thead><tr><th scope="col">Metric</th><th scope="col">${escape(target.ticker||'Target')}</th>${headers}</tr></thead>${rows}`;
    const comparisons=metrics.filter(m=>Number.isFinite(m.gap)&&(m.group!=='performance'||['revenue_growth','operating_margin','cash_flow_margin'].includes(m.key))).slice(0,3);
    el('finance-reading').hidden=!comparisons.length;
    el('finance-reading').textContent=comparisons.map(m=>`${m.label}: ${formatMetric(m.gap,m,true)} versus the selected-peer median (${m.peer_count} ${m.peer_count===1?'peer':'peers'}).`).join(' ');
    const companies=[target,...data.peers];
    el('finance-company-table').innerHTML=`<thead><tr><th scope="col">Company / fiscal year end</th>${metrics.map(m=>`<th scope="col">${escape(m.label)}</th>`).join('')}</tr></thead><tbody>${companies.map((c,i)=>`<tr class="${i===0?'finance-target-row':selected.has(c.gvkey)?'':'finance-excluded'}"><th scope="row">${i===0?`<strong>${escape(c.ticker||c.name)} · Target</strong>`:`<label class="finance-peer-label"><input type="checkbox" data-finance-peer="${c.gvkey}" ${selected.has(c.gvkey)?'checked':''}><span>${escape(c.ticker||c.name)}</span></label>`}<small>${escape(date(c.period))}${c.period!==target.period?' · Different year end':''}</small><a href="${escape(c.source_url)}" target="_blank" rel="noopener">Filed ${escape(c.filed)} ↗</a></th>${metrics.map(m=>`<td>${companyMetric(c,m)}</td>`).join('')}</tr>`).join('')}</tbody>`;
    el('finance-formulas').innerHTML=`${metrics.map(m=>`<p><strong>${escape(m.label)}:</strong> ${escape(m.formula)}.</p>`).join('')}<p>Gap = target − selected-peer median. Percentage gaps are percentage points (pp). Expense intensity and balance-sheet ratios do not have a universal better/worse direction.</p><p>${escape(data.missing_rule)} ROA and asset turnover require beginning and ending assets; ending assets alone are not substituted.</p><p>The ratio charts and medians flag peer values with an absolute modified z-score above 3.5. This uses at least four available selected peers and a positive median absolute deviation. At least three peers must remain. Company figures retain the reported values. <a href="https://itl.nist.gov/div898/handbook/eda/section3/eda35h.htm" target="_blank" rel="noopener">Outlier method ↗</a></p>`;
    el('finance-sources').innerHTML=companies.map(c=>{
      const fields=Object.entries(c.fields).filter(([,f])=>Number.isFinite(f?.value));
      if(!fields.length)return '';
      return `<details><summary>${escape(c.ticker||c.name)} · Statement inputs</summary><p><a href="${escape(c.source_url)}" target="_blank" rel="noopener">Original SEC filing ↗</a> · Accession ${escape(c.adsh)} · Values in USD</p><div class="finance-table-wrap"><table class="finance-table finance-inputs"><thead><tr><th>Field</th><th>Reported / derived value</th><th>Period end</th><th>XBRL tag / calculation</th></tr></thead><tbody>${fields.map(([key,f])=>`<tr><th>${escape(key.replace(/_/g,' '))}</th><td>${new Intl.NumberFormat('en-US',{maximumFractionDigits:2}).format(f.value)}</td><td>${escape(date(f.period))}</td><td>${fieldSource(f)}</td></tr>`).join('')}</tbody></table></div></details>`;
    }).join('');
    renderRisk();
    el('download').href=exportUrl(jobId);
    if(el('finance-group').value==='financial_income')window.FinancialDrivers.reset();
    else window.FinancialDrivers.sync(jobId,data,chartMetric);
    const panel=location.hash.slice(1);
    const anchor=`${jobId}#${panel}`;
    if(['growth-adjustment','gross-margin-forecast'].includes(panel)&&!el(panel).hidden&&openedPanel!==anchor){
      openedPanel=anchor;el(panel).scrollIntoView({block:'start'});
    }
  }

  async function load(selected){
    const id=jobId,number=++requestNumber;
    if(selected!==undefined)selectedPeers=selected;
    el('finance-status').textContent='Loading local financial statements…';
    el('finance-retry').hidden=true;
    try{
      const query=selectionQuery(selectedPeers,includeOutliers);
      const response=await fetch(`/api/jobs/${id}/financials${query}`);
      const value=await response.json();
      if(number!==requestNumber||id!==jobId)return;
      if(!response.ok)throw new Error(value.error||'Financial comparison could not be loaded.');
      if(!data&&value.status==='ready'){
        el('finance-group').value=location.hash==='#growth-adjustment'?'performance':'';
        chartMetric='';
      }
      data=value;selectedPeers=value.selected_peers;includeOutliers=!!value.include_outliers;render();
    }catch(error){
      if(number!==requestNumber||id!==jobId)return;
      if(data){selectedPeers=data.selected_peers;includeOutliers=!!data.include_outliers;render();}
      el('finance-status').textContent=error.message;
      el('finance-retry').hidden=false;
    }
  }

  function sync(run){
    if(pending.has(run.state)||!run.result){
      el('financials').hidden=true;
      window.FinancialDrivers.reset();
      if(jobId!==run.id){jobId=run.id;data=null;signature='';++requestNumber;}
      return;
    }
    el('financials').hidden=false;
    const next=`${run.id}|${run.state}|${run.result.peers.map(p=>p.gvkey).join(',')}`;
    if(next===signature)return;
    signature=next;jobId=run.id;data=null;selectedPeers=undefined;includeOutliers=false;
    el('finance-content').hidden=true;
    load();
  }

  el('finance-group').onchange=render;
  el('finance-include-outliers').onchange=event=>{includeOutliers=event.target.checked;load();};
  el('finance-chart-metric').onchange=()=>{chartMetric=el('finance-chart-metric').value;renderCharts();};
  el('finance-distributions').onclick=event=>{
    const button=event.target.closest('[data-chart-metric]');
    if(button){chartMetric=button.dataset.chartMetric;renderCharts();}
  };
  el('finance-company-table').onchange=event=>{
    if(!event.target.matches('[data-finance-peer]'))return;
    const selected=[...el('finance-company-table').querySelectorAll('[data-finance-peer]:checked')].map(input=>Number(input.dataset.financePeer));
    load(selected);
  };
  el('finance-retry').onclick=()=>load(data?.selected_peers);
  window.addEventListener('financial-drivers-updated',event=>{
    if(data?.job_id===event.detail.job_id&&data.growth_adjustment_revision!==event.detail.revision)load(selectedPeers);
  });
  return {sync,exportUrl};
})();
