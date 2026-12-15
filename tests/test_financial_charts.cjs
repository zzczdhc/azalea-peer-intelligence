const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const charts=require('../peer_lab/financial_charts.js');

const metric={key:'operating_margin',label:'Operating margin',unit:'percent',peer_median:.1,peer_count:2,gap:-.6};
const company=(gvkey,value)=>({gvkey,ticker:`C${gvkey}`,name:`Company ${gvkey}`,period:'20221231',values:{operating_margin:value}});
const fixture=()=>({target:company(1,-.5),peers:[company(2,.2),company(3,0),company(4,null)],selected_peers:[2,3,4]});

test('forecast compares Azalea and SIC3 directly when both are available',()=>{
  const elements=new Map();
  const context={window:{},document:{
    getElementById(id){
      if(!elements.has(id))elements.set(id,{});
      return elements.get(id);
    },
  }};
  vm.runInNewContext(fs.readFileSync(require.resolve('../peer_lab/gross_margin_forecast.js'),'utf8'),context);
  const forecast={
    status:'ready',period_ending:'2024-12',cutoff:'2024-02-26',base:.30,actual:null,limit:100,weight:.25,
    sic3_code:'382',sic3:{value:.30,used_baseline:true,used_count:1},
    semantic:{value:.31,peer_median_change:.04,used_count:50,candidate_count:100,peers:[]},
  };
  context.window.GrossMarginForecast.render(forecast);
  assert.equal(elements.get('gross-forecast-results').hidden,false);
  assert.equal(elements.get('gross-forecast-outcome').hidden,true);
  assert.match(elements.get('gross-forecast-actual').innerHTML,/Awaiting actual/);
  assert.match(elements.get('gross-forecast-comparison').innerHTML,/Prior-year fallback/);
  assert.doesNotMatch(elements.get('gross-forecast-comparison').innerHTML,/Absolute error/);
  assert.match(elements.get('gross-forecast-chart').innerHTML,/Azalea Top 100 31.00%/);
  assert.doesNotMatch(elements.get('gross-forecast-chart').innerHTML,/forecast-series-actual|forecast-series-sic|NaN/);

  forecast.actual={value:.32,source_url:'https://www.sec.gov/'};
  context.window.GrossMarginForecast.render(forecast);
  assert.match(elements.get('gross-forecast-chart').innerHTML,/Reported actual 32.00%/);
  assert.match(elements.get('gross-forecast-comparison').innerHTML,/Absolute error/);
  assert.match(elements.get('gross-forecast-outcome').textContent,/SIC3 382 used the prior-year fallback/);

  forecast.sic3={value:.30,peer_median_change:0,used_count:14,candidate_count:20};
  context.window.GrossMarginForecast.render(forecast);
  assert.equal(elements.get('gross-forecast-outcome').textContent,
    'Azalea Top 100 had 1.00 pp lower absolute error than SIC3 382.');

  forecast.sic3.value=.315;
  context.window.GrossMarginForecast.render(forecast);
  assert.equal(elements.get('gross-forecast-outcome').textContent,
    'SIC3 382 had 0.50 pp lower absolute error than Azalea Top 100.');

  forecast.sic3.value=.31;
  context.window.GrossMarginForecast.render(forecast);
  assert.equal(elements.get('gross-forecast-outcome').textContent,
    'Azalea Top 100 and SIC3 382 had the same absolute error.');
});

test('mixed signs share a zero baseline with finite, distinct endpoints',()=>{
  const range=charts.domain([-.5,.2,null],'percent');
  assert.ok(charts.position(-.5,range)<charts.position(0,range));
  assert.ok(charts.position(.2,range)>charts.position(0,range));
  assert.ok(charts.position(-.5,range)>=0&&charts.position(.2,range)<=100);
});

test('all zero is real data; all missing produces no chart',()=>{
  const range=charts.domain([0,0],'multiple');
  assert.equal(charts.position(0,range),50);
  assert.equal(charts.domain([null,undefined,NaN],'percent'),null);
  const data=fixture();data.target.values.operating_margin=null;data.selected_peers=[4];
  assert.equal(charts.bars(data,metric),'');
});

test('only selected companies with numeric data appear in the chart',()=>{
  const data=fixture();data.selected_peers=[2,4];
  assert.deepEqual(charts.model(data,metric).rows.map(c=>c.gvkey),[2,1]);
  assert.equal(charts.model(data,metric).rows[1].isTarget,true);
});

test('the chart scale excludes flagged peers and restores their raw values on request',()=>{
  const data=fixture();
  data.peers[0].values.operating_margin=-118;
  const flagged={...metric,outlier_peer_ids:[2]};
  assert.doesNotMatch(charts.bars(data,flagged),/data-company="2"/);
  assert.ok(charts.model(data,flagged).range.min>-1);
  data.include_outliers=true;
  assert.match(charts.bars(data,flagged),/data-company="2"/);
  assert.ok(charts.model(data,flagged).range.min<=-118);
});

test('zero has a marker, missing companies are hidden, and bar output stays finite',()=>{
  const html=charts.bars(fixture(),metric);
  assert.match(html,/finance-bar-zero-value/);
  assert.doesNotMatch(html,/data-company="4"|Not available|NaN|Infinity|undefined/);
  assert.equal((html.match(/class="finance-bar-fill"/g)||[]).length,3);
});

test('negative bars extend to zero and do not become positive-only bars',()=>{
  const html=charts.bars(fixture(),metric);
  const row=html.slice(html.indexOf('data-company="1"'),html.indexOf('finance-bar-value',html.indexOf('data-company="1"')));
  const fill=row.match(/finance-bar-fill" style="left:([\d.]+)%;width:([\d.]+)%/);
  const zero=row.match(/finance-bar-zero" style="left:([\d.]+)%/);
  assert.ok(Number(fill[1])<Number(zero[1]));
  assert.ok(Math.abs(Number(fill[1])+Number(fill[2])-Number(zero[1]))<.0001);
});

test('overview keeps missing target distinct from zero and reports each metric coverage',()=>{
  const data=fixture();data.target.values.operating_margin=null;
  const html=charts.overview(data,[{...metric,gap:null}],'operating_margin');
  assert.doesNotMatch(html,/target —|target-stat| gap /);
  assert.match(html,/2 peers with data/);
  assert.doesNotMatch(html,/class="distribution-target"/);
  assert.doesNotMatch(html,/NaN|Infinity/);
});

test('percentages and multiples use their own units without a composite score',()=>{
  assert.equal(charts.format(-.125,'percent'),'-12.5%');
  assert.equal(charts.format(.125,'percent',true),'+12.5 pp');
  assert.equal(charts.format(1.25,'multiple'),'1.25×');
  assert.equal(charts.format(0,'percent'),'0.0%');
  assert.equal(charts.format(null,'percent'),'—');
});

test('company labels and chart controls escape markup',()=>{
  const data=fixture();data.target.ticker='<img src=x>';data.target.name='" onmouseover="bad';
  const html=charts.bars(data,metric)+charts.overview(data,[{...metric,label:'<script>x</script>'}],'operating_margin');
  assert.doesNotMatch(html,/<img|<script/);
  assert.match(html,/&lt;img/);
});

test('adjusted growth is hidden without a filing share and displays a real zero',()=>{
  const adjusted={key:'adjusted_growth',label:'Adjusted growth',unit:'percent',peer_median:null,peer_count:0,gap:null};
  assert.equal(charts.formatMetric(0,adjusted),'0.0%');
  assert.equal(charts.formatMetric(.12,adjusted),'12.0%');
  const data=fixture();data.target.values.adjusted_growth=null;
  for(const c of data.peers)c.values.adjusted_growth=null;
  assert.equal(charts.bars(data,adjusted)+charts.overview(data,[adjusted],'adjusted_growth'),'');
});

test('metric lists hide wholly missing measures and retain target-only or peer-only values',()=>{
  const metrics=[{key:'missing',target:null,peer_median:null},{key:'target',target:0,peer_median:null},
    {key:'peer',target:null,peer_median:0},{key:'both',target:-.1,peer_median:.2}];
  assert.deepEqual(charts.availableMetrics(metrics).map(m=>m.key),['target','peer','both']);
});
