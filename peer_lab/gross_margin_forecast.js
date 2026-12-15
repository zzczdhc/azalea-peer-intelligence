'use strict';
window.GrossMarginForecast=(()=>{
  const el=id=>document.getElementById(id);
  const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const percent=value=>`${(value*100).toFixed(2)}%`;
  const points=value=>`${(value*100).toFixed(2)} pp`;
  const signedPoints=value=>`${value>0?'+':''}${points(value)}`;
  const month=new Intl.DateTimeFormat('en-US',{month:'short',year:'numeric',timeZone:'UTC'});
  let choices=[];

  function forecastChart(base,period,methods,actual,label){
    const series=methods.filter(({method})=>!method.used_baseline)
      .map(({label,method,key})=>({label,key,value:method.value}));
    if(actual)series.unshift({label:'Reported actual',key:'actual',value:actual.value});
    const values=[base,...series.map(line=>line.value)];
    const low=Math.min(...values),high=Math.max(...values);
    const padding=Math.max((high-low)*.14,.01);
    const min=low-padding,max=high+padding;
    const left=63,right=430,top=15,bottom=130;
    const y=value=>bottom-(value-min)*(bottom-top)/(max-min);
    const startY=y(base);
    const ticks=Array.from({length:5},(_,i)=>min+(max-min)*i/4).map(value=>
      `<line class="forecast-grid" x1="${left}" x2="${right}" y1="${y(value)}" y2="${y(value)}"/>
      <text x="${left-8}" y="${y(value)+4}" text-anchor="end">${(value*100).toFixed(1)}%</text>`).join('');
    const marks=series.map(({key,label,value})=>{
      const endY=y(value);
      const marker=key==='baseline'?
        `<path d="M ${right} ${endY-4} l 4 4 -4 4 -4 -4 Z"/>`:
        key==='sic'?
        `<rect x="${right-4}" y="${endY-4}" width="8" height="8"/>`:
        `<circle cx="${right}" cy="${endY}" r="4"/>`;
      return `<g class="forecast-series forecast-series-${key}">
        <title>${escape(label)}: ${percent(value)}</title>
        <line x1="${left}" x2="${right}" y1="${startY}" y2="${endY}"/>${marker}
      </g>`;
    }).join('');
    const description=`Starting ${label.toLowerCase()} ${percent(base)}. ${period}: ${series.map(({label,value})=>`${label} ${percent(value)}`).join(', ')}.`;
    return `<svg viewBox="0 0 460 161" role="img" aria-label="${escape(description)}">
      ${ticks}${marks}<circle class="forecast-start" cx="${left}" cy="${startY}" r="4"/>
      <text x="${left}" y="151" text-anchor="start">Prior year</text>
      <text x="${right}" y="151" text-anchor="end">${escape(period)}</text>
    </svg><figcaption class="forecast-legend">${series.map(({key,label})=>
      `<span><i class="forecast-series-${key}" aria-hidden="true"></i>${escape(label)}</span>`).join('')}</figcaption>`;
  }

  function draw(forecast){
    el('gross-margin-forecast').hidden=!forecast;
    if(!forecast)return;
    const label=forecast.label||'Gross margin';
    const ready=forecast.status==='ready';
    el('gross-forecast-results').hidden=!ready;
    const period=ready?month.format(new Date(forecast.period_ending+'-01T00:00:00Z')):'';
    el('gross-forecast-date').textContent=ready?`${label} · Year ending ${period} · As of ${forecast.cutoff}`:
      forecast.reviewed?`${label} · As of ${forecast.cutoff}`:'';
    el('gross-forecast-status').textContent=ready?'':forecast.message;
    if(!ready)return;

    const {actual,base,semantic,sic3,sic3_code,limit,weight}=forecast;
    const methods=[{label:'Prior-year baseline',method:{value:base},key:'baseline'},
                   {label:forecast.reviewed?'Reviewed D4 peers':`Azalea Top ${limit}`,method:semantic,key:'azalea'},
                   {label:`SIC3 ${sic3_code}`,method:sic3,key:'sic'}];
    const errors=actual?methods.map(({method})=>Math.abs(method.value-actual.value)):[];
    const bestError=Math.min(...errors);
    const closest=errors.filter(error=>Math.abs(error-bestError)<.00005).length===1?
      errors.indexOf(bestError):null;

    el('gross-forecast-actual').innerHTML=actual?
      `<span>Reported ${escape(label.toLowerCase())}</span><a href="${escape(actual.source_url)}" target="_blank" rel="noopener">${percent(actual.value)} ↗</a>`:
      `<span>Reported ${escape(label.toLowerCase())}</span><strong>${forecast.reviewed?'Actual unavailable':'Awaiting actual'}</strong>`;
    el('gross-forecast-comparison').innerHTML=methods.map(({label,method,key},i)=>{
      const basis=key==='baseline'?'Carries forward the last reported margin':method.used_baseline?
        `Prior-year fallback · ${method.used_count} usable peer pairs`:
        `${method.used_count} of ${method.candidate_count} paired · ${signedPoints(method.peer_median_change)} median change`;
      return `<article class="forecast-method${closest===i?' is-closer':''}">
        <h5>${escape(label)}</h5><strong class="forecast-value">${percent(method.value)}</strong>
        ${actual?`<p class="forecast-error">Absolute error <b>${points(errors[i])}</b></p>`:''}
        <p class="forecast-basis">${escape(basis)}</p>
      </article>`;
    }).join('');
    el('gross-forecast-chart').innerHTML=forecastChart(base,period,methods,actual,label);
    const outcome=el('gross-forecast-outcome');
    outcome.hidden=!actual;
    if(actual){
      const [azalea,sic]=methods.slice(1);
      const fallbacks=[azalea,sic].filter(({method})=>method.used_baseline);
      const difference=errors[2]-errors[1];
      if(fallbacks.length){
        outcome.textContent=fallbacks.map(({label})=>`${label} used the prior-year fallback.`).join(' ');
      }else if(Math.abs(difference)<.00005){
        outcome.textContent=`${azalea.label} and ${sic.label} had the same absolute error.`;
      }else{
        const [better,other]=difference>0?[azalea,sic]:[sic,azalea];
        outcome.textContent=`${better.label} had ${points(Math.abs(difference))} lower absolute error than ${other.label}.`;
      }
    }
    const basis=forecast.reviewed?'D4 uses the reviewed peers selected in the financial table. Fewer than two usable peers triggers the prior-year fallback.':
      'Azalea ranks with Semantic Top 5 cap 2.';
    el('gross-forecast-rule').textContent=`Each estimate adds ${Math.round(weight*100)}% of the median peer change to the last reported margin. Both peer filings must be public by the cutoff. ${basis}`;
    el('gross-forecast-peer-detail').hidden=!semantic.peers.length;
    el('gross-forecast-peer-summary').textContent=`${forecast.reviewed?'Reviewed D4':'Azalea'} peer filing pairs · ${semantic.used_count}`;
    el('gross-forecast-peers').innerHTML=`<thead><tr><th scope="col">Rank</th><th scope="col">Company</th><th scope="col">Prior margin</th><th scope="col">Latest margin</th><th scope="col">Change</th></tr></thead><tbody>${semantic.peers.map(peer=>
      `<tr><td${Number.isFinite(peer.score)?` title="Top 5 cap 2 score ${peer.score.toFixed(3)}"`:''}>${peer.rank}</td><th scope="row">${escape(peer.ticker)}</th>${[peer.previous,peer.current].map(fact=>
        `<td><a href="${escape(fact.source_url)}" target="_blank" rel="noopener" title="Period ending ${escape(fact.period)} · Filed ${escape(fact.filed)}">${percent(fact.value)} ↗</a></td>`).join('')}<td>${signedPoints(peer.change)}</td></tr>`).join('')}</tbody>`;
  }

  function render(data){
    choices=Array.isArray(data)?data:[];
    const picker=el('forecast-metric'), current=picker.value;
    el('forecast-metric-option').hidden=!choices.length;
    if(!choices.length){draw(data);return;}
    picker.innerHTML=choices.map(({metric,label})=>`<option value="${escape(metric)}">${escape(label)}</option>`).join('');
    const selected=choices.find(f=>f.metric===current)||choices.find(f=>f.status==='ready')||choices[0];
    picker.value=selected.metric;
    draw(selected);
  }
  el('forecast-metric').onchange=event=>draw(choices.find(f=>f.metric===event.target.value));

  return {render};
})();
