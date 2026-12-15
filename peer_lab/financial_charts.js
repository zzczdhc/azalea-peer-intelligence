'use strict';
const FinancialCharts=(()=>{
  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const format=(value,unit,gap=false)=>{
    if(!Number.isFinite(value))return '—';
    const number=unit==='percent'?value*100:value;
    const rounded=Math.abs(number)<(unit==='percent'?.05:.005)?0:number;
    return `${gap&&rounded>0?'+':''}${rounded.toFixed(unit==='percent'?1:2)}${unit==='percent'?(gap?' pp':'%'):unit==='multiple'?'×':''}`;
  };
  const date=value=>/^\d{8}$/.test(String(value))?`${String(value).slice(0,4)}-${String(value).slice(4,6)}-${String(value).slice(6)}`:value||'Unavailable';
  const formatMetric=(value,metric,gap=false)=>format(value,metric.unit,gap);
  const availableMetrics=metrics=>metrics.filter(m=>Number.isFinite(m.target)||Number.isFinite(m.peer_median));

  function domain(values,unit){
    const valid=values.filter(Number.isFinite);
    if(!valid.length)return null;
    const low=Math.min(0,...valid),high=Math.max(0,...valid),span=high-low;
    if(span===0){const pad=unit==='percent'?.01:.1;return {min:-pad,max:pad};}
    return {min:low<0?low-span*.06:0,max:high>0?high+span*.06:0};
  }
  const position=(value,range)=>100*(value-range.min)/(range.max-range.min);

  function model(data,metric){
    const selected=new Set(data.selected_peers);
    const excluded=new Set(data.include_outliers?[]:metric.outlier_peer_ids);
    const companies=[data.target,...data.peers.filter(c=>selected.has(c.gvkey)&&!excluded.has(c.gvkey))];
    const rows=companies.map(c=>({...c,value:c.values[metric.key],isTarget:c.gvkey===data.target.gvkey}))
      .filter(c=>Number.isFinite(c.value));
    rows.sort((a,b)=>b.value-a.value||Number(b.isTarget)-Number(a.isTarget));
    return {rows,range:domain(rows.map(c=>c.value),metric.unit),median:metric.peer_median};
  }

  function bars(data,metric){
    const {rows,range,median}=model(data,metric);
    if(!range)return '';
    const zero=position(0,range),medianPosition=Number.isFinite(median)?position(median,range):null;
    return `<div class="finance-bars" role="group" aria-label="${escape(metric.label)} by company">${rows.map(c=>{
      const x=position(c.value,range);
      const description=`${c.name}: ${formatMetric(c.value,metric)}; fiscal year end ${date(c.period)}${c.isTarget?'; target company':''}`;
      return `<div class="finance-bar-row ${c.isTarget?'is-target':''}" data-company="${c.gvkey}" title="${escape(description)}"><div class="finance-bar-label"><strong>${escape(c.ticker||c.name)}</strong><small>${c.isTarget?'Target':escape(date(c.period))}</small></div><div class="finance-bar-track" aria-hidden="true"><span class="finance-bar-zero" style="left:${zero.toFixed(5)}%"></span>${medianPosition===null?'':`<span class="finance-bar-median" style="left:${medianPosition.toFixed(5)}%"></span>`}<span class="finance-bar-fill" style="left:${Math.min(zero,x).toFixed(5)}%;width:${Math.abs(x-zero).toFixed(5)}%"></span>${c.value===0?`<span class="finance-bar-zero-value" style="left:${zero.toFixed(5)}%"></span>`:''}</div><strong class="finance-bar-value">${formatMetric(c.value,metric)}</strong></div>`;
    }).join('')}<div class="finance-bar-axis" aria-hidden="true"><div></div><div class="finance-axis-track"><span class="axis-min">${format(range.min,metric.unit)}</span>${zero>18&&zero<82?`<span class="axis-zero" style="left:${zero.toFixed(5)}%">${format(0,metric.unit)}</span>`:''}<span class="axis-max">${format(range.max,metric.unit)}</span></div><div></div></div></div><p class="finance-chart-caption">${escape(metric.label)} · ${metric.peer_count} ${metric.peer_count===1?'peer':'peers'} with data. ${metric.unit==='percent'?'Values shown as percentages. ':metric.unit==='multiple'?'Values shown as multiples (×). ':''}Companies are ordered by value.</p>`;
  }

  function overview(data,metrics,active){
    return metrics.map(metric=>{
      const {rows,range,median}=model(data,metric),target=data.target.values[metric.key];
      if(!range)return '';
      const map=value=>16+position(value,range)*3.28;
      const peers=rows.filter(c=>!c.isTarget),hasTarget=Number.isFinite(target),hasMedian=Number.isFinite(median);
      const description=[metric.label,hasTarget?`target ${formatMetric(target,metric)}`:null,
        hasMedian?`peer median ${formatMetric(median,metric)}`:null,`${metric.peer_count} peers with data`].filter(Boolean).join(' · ');
      const graphic=`<svg viewBox="0 0 360 64" role="img" aria-label="${escape(description)}"><line class="distribution-track" x1="16" x2="344" y1="30" y2="30"/><line class="distribution-zero" x1="${map(0)}" x2="${map(0)}" y1="8" y2="43"/>${peers.map(c=>`<circle class="distribution-peer" cx="${map(c.value)}" cy="30" r="4"><title>${escape(c.ticker||c.name)}: ${formatMetric(c.value,metric)} · FY ${escape(date(c.period))}</title></circle>`).join('')}${hasMedian?`<line class="distribution-median" x1="${map(median)}" x2="${map(median)}" y1="21" y2="41"><title>Peer median: ${formatMetric(median,metric)}</title></line>`:''}${hasTarget?`<path class="distribution-target" d="M ${map(target)} 10 l 6 7 l -6 7 l -6 -7 Z"><title>${escape(data.target.ticker||'Target')}: ${formatMetric(target,metric)}</title></path><line class="distribution-stem" x1="${map(target)}" x2="${map(target)}" y1="23" y2="32"/>`:''}<text x="16" y="60">${format(range.min,metric.unit)}</text><text x="344" y="60" text-anchor="end">${format(range.max,metric.unit)}</text></svg>`;
      const stats=`${hasTarget?`<span class="target-stat">${escape(data.target.ticker||'Target')} <b>${formatMetric(target,metric)}</b></span>`:''}${hasMedian?`<span>Median <b>${formatMetric(median,metric)}</b></span>`:''}`;
      const gap=Number.isFinite(metric.gap)?`${formatMetric(metric.gap,metric,true)} gap · `:'';
      return `<article class="finance-distribution"><button type="button" class="finance-metric-pick" data-chart-metric="${escape(metric.key)}" aria-pressed="${metric.key===active}">${escape(metric.label)} <span aria-hidden="true">↗</span></button><div class="finance-distribution-stats">${stats}</div>${graphic}<p>${gap}${metric.peer_count} ${metric.peer_count===1?'peer':'peers'} with data</p></article>`;
    }).join('');
  }

  return {format,formatMetric,availableMetrics,domain,position,model,bars,overview};
})();
if(typeof module!=='undefined'&&module.exports)module.exports=FinancialCharts;
