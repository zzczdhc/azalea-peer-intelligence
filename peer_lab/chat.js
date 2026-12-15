'use strict';
const $=id=>document.getElementById(id),esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const activeStates=new Set(['queued','retrieving','reviewing','supplementing']);
const hasChinese=value=>/[\u3400-\u9fff]/.test(value||'');
let metadata,run,timer,requestedJob,lastJob,recentRuns=JSON.parse(localStorage.getItem('peer-chat-history-v1')||'[]');
let customDraft={question:'',criteria:''};
let liveModel;
const reviewedD4='d4_clean';
const label=c=>`${c.ticker||'—'} · ${c.name} · ${c.gvkey}`;
function modeLabel(request){
  const k=request.top_k||request.review_k;
  if(request.benchmark===reviewedD4)return `Saved evaluation · Top ${k} shortlist`;
  return `${request.benchmark==='d4'?'Fixed D4 question':'Custom question'} · Rewrite ${request.llm_rewrite===false?'off':'on'} · Final review ${request.do_llm===false?'off':'on'}${k?` · Top ${k}`:''}`;
}
const defaultTopK=review=>review?metadata.policy.review_limit:metadata.policy.result_cap;
function updateTopKDefault(){
  $('top-k').placeholder=`Default (${defaultTopK($('llm-review').checked)})`;
}
async function api(url,options){const response=await fetch(url,options);const data=await response.json();if(!response.ok)throw new Error(hasChinese(data.error)?'The request could not be completed. Please check the company and question.':data.error||'Request failed.');return data;}
function selectCompany(g){$('company').value=label(metadata.companies.find(c=>c.gvkey===g));suggest();}
function suggest(){
  const text=$('company').value.toLowerCase();
  const selected=matchingCompanies();
  if(selected.length===1){
    const example=metadata.presets.find(p=>p.question===$('question').value);
    if(example&&example.target!==selected[0].gvkey)$('question').value=metadata.d4_question;
  }
  $('companies').innerHTML=metadata.companies.filter(c=>label(c).toLowerCase().includes(text)).slice(0,30).map(c=>`<option value="${esc(label(c))}"></option>`).join('');
}
function matchingCompanies(){const text=$('company').value.trim().toLowerCase();return metadata.companies.filter(c=>label(c).toLowerCase()===text||c.name.toLowerCase()===text||String(c.gvkey)===text||(c.ticker||'').toLowerCase().split(/[,\s]+/).includes(text));}
function target(){const exact=matchingCompanies();if(exact.length!==1)throw new Error('Please select a company from the list.');return exact[0].gvkey;}
function setD4Benchmark(enabled){
  const question=$('question'),criteria=$('criteria');
  $('d4-benchmark').checked=enabled;
  $('custom-question').checked=!enabled;
  if(enabled!==question.disabled){
    if(enabled)customDraft={question:question.value,criteria:criteria.value};
    question.value=enabled?metadata.d4_question:customDraft.question;
    criteria.value=enabled?'':customDraft.criteria;
  }
  question.disabled=criteria.disabled=$('examples').disabled=enabled;
  $('question-examples').hidden=$('additional-criteria').hidden=enabled;
  $('company').placeholder='Search by company name or ticker';
  showModelStatus();
  suggest();
}
function changeModelOption(){
  updateTopKDefault();
}
function loadRequest(request){
  selectCompany(request.target);
  const fixed=request.benchmark==='d4'||request.benchmark===reviewedD4;
  setD4Benchmark(fixed);
  $('llm-rewrite').checked=request.llm_rewrite!==false;
  $('llm-review').checked=request.do_llm!==false;
  const k=request.review_k;
  $('top-k').value=Number.isInteger(k)&&k>=1&&k<=metadata.max_top_k&&k!==defaultTopK($('llm-review').checked)?k:'';
  updateTopKDefault();
  if(!fixed){
    $('question').value=request.question;
    $('criteria').value=request.criteria||'';
  }
}
function renderEvaluation(rows){
  const labels={gross_margin:'Gross margin',operating_margin:'Operating margin',net_margin:'Net margin',roa:'ROA',
    revenue_growth:'Revenue growth',operating_cash_flow_margin:'Operating cash flow margin',
    liabilities_to_assets:'Liabilities / assets',stock_return:'Monthly stock total return'};
  const methods={clean_review:'D4',sic3:'SIC3',tfidf:'Business TF-IDF',sic3_review:'SIC3 + review',tfidf_review:'TF-IDF + review'};
  const format=value=>value==null?'—':`${(100*value).toFixed(2)}%`;
  $('d4-evaluation-table').innerHTML=`<thead><tr><th scope="col">Metric</th>${Object.values(methods).map(label=>`<th scope="col">${label}</th>`).join('')}</tr></thead><tbody>${rows.map(row=>
    `<tr><th scope="row">${esc(labels[row.metric])}</th>${Object.keys(methods).map(key=>`<td>${format(row[key])}</td>`).join('')}</tr>`).join('')}</tbody>`;
}
function quotes(items,side){return (items||[]).map(q=>`<div class="evidence"><div class="evidence-label">${side} · ${esc(q.section_name||q.section)} · ${Number.isInteger(q.chunk_index)?`Chunk ${q.chunk_index+1}`:esc(q.id)}</div><blockquote>${esc(q.text)}</blockquote><a href="${esc(q.source_url)}" target="_blank" rel="noopener">Open this excerpt in context ↗</a></div>`).join('');}
function reviewText(review,kind){const keys={similarity:['similarity_en','similarity_zh'],difference:['difference_en','difference_zh'],reason:['reason_en','description_zh']};const text=review?.[keys[kind][0]]||review?.[keys[kind][1]]||'';return hasChinese(text)?'The original explanation is available in the export.':text;}
function differenceText(review){const text=reviewText(review,'difference');if(review?.decision==='reserve')return text;return /not (?:explicitly |clearly )?(?:disclos|mention|specif)|does not (?:disclos|mention|specif)|not enough|insufficient|cannot confirm|unclear|information gap|undisclosed/i.test(text)?'The excerpts do not establish a specific business difference. Missing disclosure does not mean the company lacks that activity.':text;}
const criterionStatus={met:'Met',not_met:'Not met',insufficient_evidence:'Insufficient evidence'};
function criterionDetails(review,shortLabels=false){
  return (review.criterion_checks||[]).map(check=>`<div class="criterion">
    <p><strong>${esc(shortLabels?check.criterion.split(' — ',1)[0]:check.criterion)}</strong> <span class="criterion-status ${esc(check.status)}">${esc(criterionStatus[check.status])}</span></p>
    <p>${esc(check.reason_en)}</p>
    <details><summary>Filing excerpts</summary>${quotes(check.citations?.target,'Focal company')}${quotes(check.citations?.candidate,'Candidate')}${!check.citations?.target?.length&&!check.citations?.candidate?.length?'<p>No supporting excerpts were identified.</p>':''}</details>
  </div>`).join('');
}
function criterionCard(candidate,index,byDimension){
  const review=candidate.review,partial=candidate.match_tier==='reserve';
  const scope=review.overlap_scope==='company'?'Company-wide overlap':review.overlap_scope==='business_line'?`Business-line overlap${review.business_line?` · ${review.business_line}`:''}`:'Scope unclear from excerpts';
  const explanation=byDimension&&review.criterion_checks?.length?
    `<section class="peer-dimensions"><h4>Similarities and differences by dimension</h4>${criterionDetails(review,true)}</section>`:
    `<div class="comparison"><div><h4>Similarities</h4><p>${esc(reviewText(review,'similarity'))}</p></div>
      <div class="difference"><h4>Differences &amp; evidence gaps</h4><p>${esc(reviewText(review,'difference'))}</p></div></div>
    <details><summary>Check criteria and filing evidence</summary>${criterionDetails(review)}</details>`;
  return `<article class="peer-card${partial?' is-reserve':''}"><div class="peer-head">
    <div class="peer-number">${index+1}</div><div><h3 class="peer-name">${esc(candidate.name)}</h3>
      <div class="peer-meta">${esc(candidate.ticker)} · Filed ${esc(candidate.filed)}</div>
      <span class="match-tier${partial?' match-reserve':''}">${partial?'Partial match':'All criteria met'}</span>
      <p class="peer-meta">${esc(scope)}</p></div>
    <span class="peer-score">${review.matched_criteria}/${review.total_criteria} criteria</span></div>
    ${explanation}</article>`;
}
function retrievalCard(candidate,index){
  const passages=candidate.retrieved_passages||candidate.evidence.filter(q=>Number.isFinite(q.score));
  return `<article class="peer-card"><div class="peer-head">
    <div class="peer-number">${index+1}</div><div><h3 class="peer-name">${esc(candidate.name)}</h3>
    <div class="peer-meta">${esc(candidate.ticker)} · Filed ${esc(candidate.filed)}</div>
    <span class="match-tier match-reserve">Unreviewed candidate</span></div>
    <span class="peer-score">Semantic ${esc(candidate.semantic_score.toFixed(3))}</span></div>
    <details><summary>Matched semantic chunks</summary>${quotes(passages,'Retrieved') || '<p>No ranked passages available.</p>'}</details></article>`;
}
function progressText(value){if(!hasChinese(value.message))return value.message;const r=value.result;if(value.state==='complete')return `Found ${r?.peers?.length||0} comparable companies.`;if(value.state==='cancelled')return 'Stopped. Completed results have been retained.';if(value.state==='failed')return 'This query could not be completed.';if(value.state==='reviewing')return `Reviewing companies · ${value.reviewed||0} checked`;return value.state==='supplementing'?'Running one additional search…':'Retrieving companies and filing excerpts…';}
function render(){
  const busy=activeStates.has(run.state),result=run.result,peers=result?.peers||[];
  const retrievalOnly=run.request.do_llm===false;
  const reserves=peers.filter(c=>c.match_tier==='reserve').length,supported=peers.length-reserves;
  const policy=result?.policy||run.request.policy||(result?{}:metadata.policy);
  const specification=result?.question_specification;
  const archivedD4=run.request.benchmark===reviewedD4;
  const byDimension=specification?.criterion_mode==='profile_overlap'||run.request.benchmark==='d4';
  const fixedReview=Number.isInteger(policy.result_cap);
  const displayCap=retrievalOnly?(run.request.review_k||policy.result_cap):(policy.result_cap||policy.peer_goal||5);
  window.FinancialPanel.sync(run);
  $('empty').hidden=true;$('answer').hidden=false;$('asked-question').textContent=run.request.question;
  $('run-mode').textContent=modeLabel(run.request);
  const title=retrievalOnly?`Top ${peers.length} retrieved companies`:`Found ${peers.length} comparison ${peers.length===1?'candidate':'candidates'}`;
  $('answer-title').textContent=busy?'Finding companies':run.state==='complete'?title:run.state==='cancelled'?'Stopped · completed results retained':'Query incomplete';
  $('progress').hidden=run.state==='complete';
  $('progress-text').textContent=progressText(run);$('spinner').hidden=!busy;$('ask').disabled=busy;$('ask').innerHTML=busy?'Finding peers…':'Find peers <span>↗</span>';$('cancel').hidden=!busy;
  $('d4-benchmark').disabled=$('custom-question').disabled=$('open-saved-peers').disabled=busy;
  $('llm-rewrite').disabled=$('llm-review').disabled=$('top-k').disabled=busy;
  $('peer-count').innerHTML=`${peers.length}<span> / ${displayCap}</span>`;$('review-count').textContent=run.reviewed||0;
  $('peer-count-label').textContent=archivedD4?'Peers retained':'Candidates shown';
  $('round-label').textContent=fixedReview?`Top ${run.request.review_k||policy.review_limit}`:run.round===2?'Extra search':'Initial';
  $('round-note').textContent=retrievalOnly?'Semantic order':fixedReview?'Review pool':run.round===2?'Up to 30 additional candidates':'Start with 30 candidates';
  $('outcome').hidden=busy||run.state!=='complete';$('outcome').classList.toggle('shortage',!retrievalOnly&&(specification?peers.length===0:fixedReview?supported===0:!result?.goal_met));
  if(retrievalOnly){
    $('outcome').textContent='Ranked by semantic similarity across the full filing corpus. Business comparability is unassessed.';
  }else if(specification){
    const total=result.supported_count;
    $('outcome').textContent=total===0?'No reviewed company met a criterion. See the screening record for the evidence.':
      `${total>peers.length?`${total} companies met a criterion. `:''}Ranked by criteria met, then by semantic rank.`;
  }else if(fixedReview){
    const total=result?.supported_count||0;
    $('outcome').textContent=total>displayCap?`Showing the ${displayCap} strongest of ${total} supported matches by business fit.`:
      total===0?`The reviewed shortlist contained no supported matches. See the screening record for each assessment.`:
        `Showing all ${total} supported ${total===1?'match':'matches'} from the reviewed shortlist.`;
  }else{
    $('outcome').textContent=`Reviewed ${run.reviewed||0} companies and saved ${supported} supported matches and ${reserves} reserves.`;
  }
  $('peer-list').innerHTML=retrievalOnly?peers.map(retrievalCard).join(''):peers.map((c,i)=>{if(specification)return criterionCard(c,i,byDimension);const review=c.review,reserve=c.match_tier==='reserve';return `<article class="peer-card${reserve?' is-reserve':''}"><div class="peer-head"><div class="peer-number">${i+1}</div><div><h3 class="peer-name">${esc(c.name)}</h3><div class="peer-meta">${esc(c.ticker)} · Filed ${esc(c.filed)} · ${c.round===2?'Additional search':'Initial search'}</div><span class="match-tier${reserve?' match-reserve':''}">${reserve?'Reserve · partial match':'Supported match'}</span></div><span class="peer-score">Fit ${review.relevance_score}</span></div>${review.final_decision?`<p class="result-note">${esc(review.reason_en)}</p>`:''}<div class="comparison"><div><h4>${review.final_decision?'Similarities in the cited assessment':reserve?'Similarities · Why it is a reserve':'Similarities · Why it qualifies'}</h4><p>${esc(reviewText(review,'similarity'))}</p></div><div class="difference"><h4>Differences &amp; open questions</h4><p>${esc(differenceText(review))}</p></div></div><details><summary>Check source excerpts</summary>${review.final_decision?'':`<p class="result-note">${esc(reviewText(review,'reason'))}</p>`}${quotes(review.citations?.candidate,'Candidate')}${quotes(review.citations?.target,'Focal company')}</details></article>`;}).join('');
  $('result-nav').hidden=busy||!result;
  $('peers-link').hidden=!peers.length;
  $('financials-link').hidden=$('financials').hidden;
  $('audit-link').hidden=retrievalOnly;
  const profile=result?.d4_profile;
  $('d4-profile').hidden=!profile;
  if(profile)$('d4-profile-fields').innerHTML=Object.entries(profile.fields).map(([name,value])=>`<p><strong>${esc(name)}</strong><br>${esc(value)}</p>`).join('');
  $('download').hidden=!result;$('scope').hidden=!result;$('audit').hidden=!result||retrievalOnly;
  if(!result)return;
  $('download').hidden=false;$('download').href=window.FinancialPanel.exportUrl(run.id);
  const source=result.retrieval_source||(result.saved_question_key?'Saved development ranking for this exact question':'Live multi-route retrieval for this question');
  const scope=result.review_note||'';
  const archived=result.candidates.filter(c=>c.review?.final_archive_batch).length;
  const archiveNote=archived?`<p>${archived} final decisions reused from matching evaluation requests and filing evidence.</p>`:'';
  const selectedScope=specification?.scope==='company'?'<p><strong>Requested scope:</strong> Whole company</p>':
    specification?.scope==='business_line'?`<p><strong>Requested scope:</strong> Business line · ${esc(specification.scope_detail)}</p>`:'';
  const reporting=specification?.reporting_preferences?.length?`<p><strong>Presentation:</strong> ${esc(specification.reporting_preferences.join(' '))}</p>`:'';
  $('scope-content').innerHTML=`${selectedScope}<p><strong>Retrieval question:</strong> ${esc(result.question_en)}</p><p><strong>Business criteria:</strong></p><ol>${result.criteria.map(c=>`<li>${esc(c)}</li>`).join('')}</ol>${reporting}<p>${esc(source)}.${result.supplement_source?` ${esc(result.supplement_source)}.`:''}</p><p>${esc(scope)}</p>${archiveNote}`;
  if(retrievalOnly)return;
  const s=result.screening_summary;$('audit-title').textContent=specification?`Screening record · ${s.kept} full / ${s.reserved} partial / ${s.excluded} excluded / ${s.uncertain} uncertain / ${s.pending} not reviewed`:`Screening record · ${s.kept} supported / ${s.reserved||0} reserves / ${s.excluded} excluded / ${s.uncertain} uncertain / ${s.pending} not reviewed`;
  const decisions={keep:'Supported match',reserve:'Reserve · partial match',exclude:'Excluded',uncertain:'Uncertain'};
  $('audit-content').innerHTML=result.candidates.map(c=>`<div class="audit-row"><strong>${esc(c.name)}</strong><span>${c.review?.criterion_checks?`${c.review.matched_criteria}/${c.review.total_criteria} criteria met`:c.review?decisions[c.review.decision]:'Not reviewed'}</span><p>${esc(c.review?reviewText(c.review,'reason'):'This candidate was not reviewed; no eligibility conclusion was made.')}</p>${c.review?.criterion_checks?`<details><summary>Check criteria and filing evidence</summary>${criterionDetails(c.review)}</details>`:''}</div>`).join('');
}
async function poll(id){requestedJob=id;try{let next=await api(`/api/jobs/${id}`);if(requestedJob!==id)return;run=next;if(lastJob!==id){loadRequest(run.request);lastJob=id;}render();if(!activeStates.has(run.state)&&run.result?.peers?.some(c=>hasChinese(c.review?.similarity_zh)&&!c.review?.similarity_en)){$('progress').hidden=false;$('progress-text').textContent='Preparing English explanations for this saved result…';$('spinner').hidden=false;$('ask').disabled=true;next=await api(`/api/jobs/${id}/english`,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});if(requestedJob!==id)return;run=next;render();}if(activeStates.has(run.state))timer=setTimeout(()=>poll(id),2000);}catch(e){$('form-error').textContent=e.message;$('ask').disabled=false;$('spinner').hidden=true;$('cancel').hidden=true;}}
function renderHistory(){$('history').hidden=!recentRuns.length;$('history-list').innerHTML=recentRuns.map(h=>`<button type="button" data-run="${esc(h.id)}" title="${esc(h.question)}">${esc(h.question)}<small class="history-mode">${esc(modeLabel(h))}</small></button>`).join('');$('history-list').querySelectorAll('button').forEach(b=>b.onclick=()=>{if(run&&activeStates.has(run.state))return;clearTimeout(timer);poll(b.dataset.run);const u=new URL(location.href);u.searchParams.set('job',b.dataset.run);window.history.replaceState(null,'',u);});}
async function startRun(body){
  if(!body.question)throw new Error('Please describe the business you want to compare.');
  $('ask').disabled=true;$('ask').textContent='Submitting…';
  const answer=await api('/api/jobs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  recentRuns=[{...body,id:answer.id},...recentRuns].slice(0,8);
  localStorage.setItem('peer-chat-history-v1',JSON.stringify(recentRuns));renderHistory();
  const u=new URL(location.href);u.searchParams.set('job',answer.id);window.history.replaceState(null,'',u);
  clearTimeout(timer);await poll(answer.id);
}
$('ask-form').onsubmit=async e=>{e.preventDefault();$('form-error').textContent='';try{const fixed=$('d4-benchmark').checked;
    const g=target();
    const body=fixed?{target:g,benchmark:'d4',question:metadata.d4_question}:
      {target:g,question:$('question').value.trim(),criteria:$('criteria').value.trim()};
    const review=$('llm-review').checked;
    const depth=$('top-k').value===''?defaultTopK(review):$('top-k').valueAsNumber;
    Object.assign(body,{llm_rewrite:$('llm-rewrite').checked,do_llm:review,top_k:depth});
    await startRun(body);
  }catch(error){$('form-error').textContent=error.message;$('ask').disabled=false;$('ask').innerHTML='Find peers <span>↗</span>';}};
$('cancel').onclick=async()=>{if(run){$('cancel').disabled=true;try{await api(`/api/jobs/${run.id}/cancel`,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});}finally{$('cancel').disabled=false;}}};
$('question').onkeydown=e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();if(!$('ask').disabled)$('ask-form').requestSubmit();}};
async function updateModelStatus(){
  try{liveModel=await api('/api/llm');}catch{liveModel={available:false};}
  showModelStatus();
}
function showModelStatus(){
  const status=$('model-status');
  if(!liveModel){status.textContent='Checking live review model';status.classList.remove('online');return;}
  const model=liveModel;
  const provider=model.provider==='openai'?'OpenAI API':'Local model';
  status.textContent=`${provider} ${model.available?'connected':'unavailable'}`;
  status.title=model.available?model.model:model.reason||'';
  status.classList.toggle('online',model.available);
}
$('audit-link').onclick=()=>{$('audit').open=true;};
$('open-evaluation').onclick=()=>{
  if(!$('d4-evaluation-table').rows.length)renderEvaluation(metadata.d4_snapshot.evaluation);
  $('d4-evaluation').showModal();
};
$('open-saved-peers').onclick=async()=>{
  $('saved-peer-error').textContent='';
  try{
    const g=Number($('saved-company').value);
    if(!g)throw new Error('Please choose a saved company.');
    await startRun({target:g,benchmark:reviewedD4,question:metadata.d4_question,llm_rewrite:true,do_llm:true,top_k:metadata.d4_snapshot.limit});
    $('d4-evaluation').close();
  }catch(error){$('saved-peer-error').textContent=error.message;$('ask').disabled=false;$('ask').innerHTML='Find peers <span>↗</span>';}
};
async function init(){metadata=await api('/api/meta');
  $('company-count').textContent=`${metadata.company_count.toLocaleString('en-US')} companies`;
  $('top-k').max=metadata.max_top_k;
  $('open-evaluation').hidden=!metadata.d4_snapshot?.evaluation?.length;
  $('llm-rewrite').onchange=$('llm-review').onchange=changeModelOption;
  updateTopKDefault();
  $('company').oninput=suggest;
  $('d4-benchmark').onchange=()=>setD4Benchmark(true);
  $('custom-question').onchange=()=>setD4Benchmark(false);
  setD4Benchmark(true);
  const titles={SPGI:'Credit ratings',CLVT:'Research & professional information',ITRI:'Smart utility meters',DAR:'Animal byproduct processing',OTIS:'Elevators & maintenance',LUV:'Scheduled passenger airlines',OMER:'Complement drug development',EOG:'Oil & gas production',EXC:'Regulated electric utilities',FULT:'Deposit-taking banks',ARR:'Agency residential MBS'};
  $('examples').innerHTML='<option value="">Choose an example…</option>'+metadata.presets.map((p,i)=>`<option value="${i}">${esc(p.label)} · ${esc(titles[p.label]||'Business peers')}</option>`).join('');
  $('examples').onchange=()=>{
    if($('examples').value==='')return;
    const p=metadata.presets[Number($('examples').value)];
    setD4Benchmark(false);selectCompany(p.target);
    $('question').value=p.question;$('criteria').value='';
  };
  const savedTargets=new Set(metadata.d4_snapshot?.targets||[]);
  $('saved-company').innerHTML='<option value="">Choose a company…</option>'+metadata.companies.filter(c=>savedTargets.has(c.gvkey)).map(c=>`<option value="${c.gvkey}">${esc(label(c))}</option>`).join('');
  $('ask').disabled=false;$('ask').innerHTML='Find peers <span>↗</span>';
  renderHistory();updateModelStatus();
  const id=new URLSearchParams(location.search).get('job');if(id)await poll(id);
}
init().catch(e=>{$('form-error').textContent=e.message;});
