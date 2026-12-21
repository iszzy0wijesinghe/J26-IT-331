// Read-only GeoNex evidence dashboard. NO sample data, client-generated counts or emergency actions.
import { endpoints, getJson } from './api.js';
import {
  c4RenderAlertExplorer,
  c4RenderEvidenceWorkspace,
  c4StyleCoreEvidencePage,
} from './c4/c4_security.js';

export const EVIDENCE_ROUTES = new Set(['integrity','c1','c2','backup','correlations','golden','security','c4','security-alerts','rejections']);
const filters = { window_hours: '168', source: 'PHYSICAL_DEMO', zone: '' };
let selectedSensor = '';

function h(tag, cls = '', ...children) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined) continue;
    n.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return n;
}
function fmt(number) { return number === null || number === undefined ? '—' : new Intl.NumberFormat().format(number); }
function date(when) {const d=new Date(when);return Number.isNaN(d.valueOf())?'—':d.toLocaleString();}
function num(n){return typeof n==='number' && Number.isFinite(n) ? n.toFixed(2).replace(/\.00$/, '') : '—';}
function note(text, style='') {return h('div',`notice ${style}`,text);}
function section(title, subtitle, ...children) {return h('section','panel',h('h2','',title),h('p','muted',subtitle),...children);}
function empty(title, detail){return h('div','empty-state',h('h3','',title),h('p','muted',detail));}
function metric(title, value, detail){return h('div','metric',h('span','',title),h('strong','',value),h('small','',detail));}
function table(headers, rows){
  if(!rows.length)return empty('No stored records for these filters','This is not a safe-state indication. Confirm component publishers and choose an appropriate time window/source.');
  const t=h('table','data-table'), head=h('thead'), body=h('tbody');
  head.append(h('tr','',headers.map(x=>h('th','',x))));
  for(const row of rows)body.append(h('tr','',row.map(x=>h('td','',x == null?'—':String(x)))));
  t.append(head,body);return h('div','table-wrap',t);
}
function control(label,values,current,onchange){
  const select=h('select','evidence-select');select.setAttribute('aria-label',label);
  for(const [id,name] of values){const op=h('option','',name);op.value=id;select.append(op);} select.value=current;
  select.addEventListener('change',()=>onchange(select.value));return h('label','evidence-filter',h('span','',label),select);
}
const p = (e,key) => e.payload && e.payload[key] !== undefined ? e.payload[key] : '—';
function reasons(e){const v=p(e,'reason_codes'); return Array.isArray(v) ? (v.join(', ') || 'No reason codes') : '—';}
function securityReason(e){return [p(e,'routing_outcome'),reasons(e)].join(' · ');}

function graph(items) {
  // Only display verified stored records. Group by actual sensor identity AND unit.
  const withValues=items.filter(x=>typeof x.value==='number' && Number.isFinite(x.value) && x.sensor_id);
  const svgWrap=h('div','evidence-chart');
  if(!withValues.length)return empty('No chartable measurements','The read-only API has not returned numerical readings from the selected source and period.');
  const sensorIds=[...new Set(withValues.map(x=>x.sensor_id))];
  if(!sensorIds.includes(selectedSensor))selectedSensor=sensorIds[0];
  const sensorChooser=control('Sensor instance',sensorIds.map(x=>[x,x]),selectedSensor,v=>{selectedSensor=v;chartRoot.replaceWith(graph(items));});
  const chartRoot=h('div','evidence-graph-root');
  const selected=withValues.filter(x=>x.sensor_id===selectedSensor);
  const types=['raw','c1_clean','golden','backup_recovered'];
  const colors={raw:'#6b82a9',c1_clean:'#168b87',golden:'#3449a5',backup_recovered:'#a87931'};
  const widths={raw:1.8,c1_clean:2.2,golden:2.1,backup_recovered:2.1};
  const byType=Object.fromEntries(types.map(t=>[t,selected.filter(x=>x.kind===t)]));
  const points=selected.map(x=>({x:Date.parse(x.at),y:Number(x.value)})).filter(x=>Number.isFinite(x.x)&&Number.isFinite(x.y));
  if(points.length === 0)return empty('Invalid chart times','Stored timestamps could not be plotted.');
  const minX=Math.min(...points.map(x=>x.x)), maxX=Math.max(...points.map(x=>x.x));
  const minY=Math.min(...points.map(x=>x.y)), maxY=Math.max(...points.map(x=>x.y));
  const padY=(maxY-minY||1)*0.15, low=minY-padY, high=maxY+padY;
  const W=820,H=270,L=64,R=22,T=18,B=35;
  const x=a=> L + (a-minX)/(maxX-minX||1)*(W-L-R);
  const y=a=> H-B-(a-low)/(high-low)*(H-B-T);
  const svgNS='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(svgNS,'svg');
  svg.setAttribute('viewBox',`0 0 ${W} ${H}`);svg.setAttribute('role','img');
  svg.setAttribute('aria-label',`Real stored sensor readings for ${selectedSensor}; colored lines represent raw, C1 CLEAN, Golden and Backup-only records.`);
  function line(x1,y1,x2,y2,stroke,sw=1,dash=''){
    const l=document.createElementNS(svgNS,'line');Object.entries({x1,y1,x2,y2,stroke,'stroke-width':sw}).forEach(([k,v])=>l.setAttribute(k,String(v)));if(dash)l.setAttribute('stroke-dasharray',dash);svg.append(l);
  }
  function text(x,y,value,anchor='start'){
    const t=document.createElementNS(svgNS,'text');t.setAttribute('x',String(x));t.setAttribute('y',String(y));t.setAttribute('text-anchor',anchor);t.setAttribute('fill','#65768e');t.setAttribute('font-size','12');t.textContent=String(value);svg.append(t);
  }
  for(let i=0;i<5;i++){
    const yy=T+i*(H-B-T)/4;line(L,yy,W-R,yy,'#e6ebf3');
    text(L-10,yy+4,num(high-(high-low)*i/4),'end');
  }
  for(let i=0;i<4;i++){
    const xx=L+i*(W-L-R)/3;
    text(xx,H-10,date(new Date(minX+(maxX-minX)*i/3).toISOString()).split(',')[0],'middle');
  }
  for(const kind of types){
    const pts=byType[kind].map(v=>({x:Date.parse(v.at),y:v.value})).filter(v=>Number.isFinite(v.x)&&Number.isFinite(v.y)).sort((a,b)=>a.x-b.x);
    if(!pts.length)continue;
    const path=document.createElementNS(svgNS,'path');
    path.setAttribute('d',pts.map((pt,i)=>`${i===0?'M':'L'} ${x(pt.x).toFixed(2)} ${y(pt.y).toFixed(2)}`).join(' '));
    path.setAttribute('fill','none');path.setAttribute('stroke',colors[kind]);path.setAttribute('stroke-width',widths[kind]);
    path.setAttribute('stroke-linecap','round');path.setAttribute('stroke-linejoin','round');
    svg.append(path);
    if(pts.length===1){const circle=document.createElementNS(svgNS,'circle');circle.setAttribute('cx',x(pts[0].x));circle.setAttribute('cy',y(pts[0].y));circle.setAttribute('r','4');circle.setAttribute('fill',colors[kind]);svg.append(circle);}
  }
  const labels={raw:'Raw IoT observations',c1_clean:'C1 labeled CLEAN',golden:'Golden accepted records',backup_recovered:'Golden / Backup provenance'};
  const legend=h('div','evidence-legend',types.map(k=>h('span','evidence-legend-item',h('i',`legend-${k}`),`${labels[k]} (${byType[k].length})`)));
  const unit=selected.find(x=>x.unit)?.unit;
  const sourceNote=h('p','muted',`Sensor: ${selectedSensor} · Unit: ${unit||'not specified'} · Chart points come only from persisted records. C1-clean does not independently imply C4-accepted.`);
  svgWrap.append(sensorChooser,svg,legend,sourceNote);
  chartRoot.append(svgWrap);return chartRoot;
}

function renderPage(root, route, data, alertFilters){
  const wrap=h('div','page-content');
  if(data.status==='NOT_CONNECTED'){
    wrap.append(note('Database read access is disabled. Set GEONEX_OBSERVABILITY_DB_ENABLED=1 after migrations in the local developer preview.','notice--amber'));
    wrap.append(empty('No fabricated monitoring data', 'Raw IoT, component assessment, Golden and C4 records will appear after the actual publishers persist them.'));
    root.append(wrap);return;
  }
  wrap.append(note(`SOURCE: ${data.source_scope} · ${data.window_hours}h window · STORED DATABASE RECORDS · Refreshed ${date(data.generated_at)} · Not a certified live safety feed`));
  if(data.more_rows_possible)wrap.append(note(`Recent detail results are capped at ${data.max_events_scanned} events. Headline metrics use full matching counts; reason-code summaries are sampled.`,'notice--amber'));
  const totals=data.totals||{};
  if(route==='integrity'){
    wrap.append(h('div','metrics',[
      metric('Raw observations',fmt(totals.raw_observations),'Original IoT evidence; never overwritten'),
      metric('C1 CLEAN assessments',fmt(totals.c1_clean),'Classification, not proof of C4 trust'),
      metric('C2 silence episodes',fmt(totals.c2_silence_events),'Mode-aware event evidence'),
      metric('Golden observations',fmt(totals.golden_observations),'Accepted/derived downstream evidence'),
    ]));
    const samples=Object.entries(data.series||{}).flatMap(([kind,values])=>values.map(x=>({...x,kind})));
    wrap.append(section('Collected data vs C1-clean vs C2 recovered / Golden','Actual stored sensor values. The chosen sensor instance and unit must match; no interpolation or fabricated samples.',graph(samples)));
    wrap.append(section('Evidence completeness','Direct measurements, classified values, recovered evidence and missing values have separate histories.',h('div','metrics',[
      metric('C1 ANOMALY',fmt(totals.c1_anomaly),'Flagged measurement assessments'),
      metric('C1 VALID_EVENT',fmt(totals.c1_valid_event),'Genuine unusual environmental evidence'),
      metric('C2 backup responses',fmt(totals.c2_backup_responses),'Backup events stored'),
      metric('Last raw observation',data.last_observed_at?date(data.last_observed_at):'—','Observed timestamp, not a freshness guarantee')
    ])));
  }else if(route==='correlations'){
    const correlations=data.correlations||[];
    const cards=correlations.map(c=>h('article','evidence-correlation',
      h('h3','',`Zone ${c.zone_id} · ${date(c.detected_at)}`),
      h('p','muted',`Silence ${c.silence_event_id} / device ${c.device_id||'—'}`),
      h('p','',`C1 unusual readings (previous 30 min): ${c.c1_context_before.length}`),
      ...c.c1_context_before.map(x=>h('div','evidence-detail',`${date(x.occurred_at)} · ${p(x,'credibility_label')} · observation ${x.observation_id||'—'}`)),
      h('p','',`C2 Backup events (following 30 min): ${c.backup_activity_after.length}`),
      ...c.backup_activity_after.map(x=>h('div','evidence-detail',`${date(x.occurred_at)} · ${x.event_type} · packet ${x.packet_id||'—'}`))
    ));
    wrap.append(section('C1 suspicious-time → C2 silence → backup activity','As-of chronological association within one zone; this does not establish causal slope damage.',cards.length?cards:empty('No linked stored histories','The C1 and C2 teams must publish timestamped event records into the shared evidence store.')));
  }else if(route==='security'){
    const s=data.security||{};
    wrap.append(h('div','metrics',[
      metric('C4 evaluations',fmt(s.evaluations),'Not all raw IoT packets unless all were assessed'),
      metric('Passed packets',fmt(s.accepted_packets),'Distinct C4-ACCEPT packet IDs'),
      metric('Rejected packets',fmt(s.rejected_packets),'Distinct C4-REJECT packet IDs'),
      metric('Quarantined packets',fmt(s.quarantined_packets),'Distinct C4-QUARANTINE packet IDs')
    ]));
    wrap.append(section('Observed security posture','Percentages are C4 routing-event proportions, not an overall device-security score or landslide-risk probability.',
      h('div','metrics',[
        metric('Accepted share',s.accepted_share_pct===null?'NOT ASSESSED':`${num(s.accepted_share_pct)}%`,'ACCEPT assessments / evaluations'),
        metric('Flagged share',s.flagged_share_pct===null?'NOT ASSESSED':`${num(s.flagged_share_pct)}%`,'(REJECT + QUARANTINE) assessments / evaluations')
      ])));
    const summary=data.recent_reason_counts||[];
    wrap.append(section('Recent C4 reason codes','Reason counts from the bounded recent assessment sample, not necessarily all historical events.',table(['Reason code','Recent occurrences'],summary.map(x=>[x.reason,x.count]))));
    if(!s.evaluations)wrap.append(note('NO C4 DATA: The dashboard must not imply 100% security or LOW risk.','notice--amber'));
    else if(s.flagged)wrap.append(note('C4 flagged packets were observed. Review alert and rejection pages. This is NOT a quantified attack probability.','notice--amber'));
  }else{
    const headings={
      c1:['Observed at','Zone','Device','Observation','C1 label','Confidence','Reasons'],
      c2:['Time','Zone','Device','Event','Diagnosis / state','Recommended action','Evidence'],
      backup:['Time','Zone','Backup device','Activity','Packet / observation','Status','Provenance'],
      golden:['Time','Zone','Device','Observation','Value','Provenance','C1 / C4'],
      c4:['Time','Zone','Device','Packet','Outcome','Mandatory pass','Reason codes'],
      'security-alerts':['Time','Zone','Device','Packet','Outcome','Score','Reason codes'],
      rejections:['Time','Zone','Device','Packet','Outcome','Mandatory pass','Why rejected'],
    };
    const mapper={
      c1:e=>[date(e.occurred_at),e.zone_id,e.device_id,e.observation_id,p(e,'credibility_label'),num(p(e,'confidence')),reasons(e)],
      c2:e=>[date(e.occurred_at),e.zone_id,e.device_id,e.event_type,p(e,'failure_type')==='—'?p(e,'state'):p(e,'failure_type'),p(e,'recommended_action'),reasons(e)],
      backup:e=>[date(e.occurred_at),e.zone_id,e.device_id,e.event_type,[e.packet_id,e.observation_id].filter(Boolean).join(' / '),p(e,'status'),p(e,'recovery_provenance')],
      golden:e=>[date(e.occurred_at),e.zone_id,e.device_id,e.observation_id,num(p(e,'value'))+' '+(p(e,'unit')==='—'?'':p(e,'unit')),p(e,'recovery_provenance'),[p(e,'credibility_label'),p(e,'trust_label')].join(' / ')],
      c4:e=>[date(e.occurred_at),e.zone_id,e.device_id,e.packet_id,p(e,'routing_outcome'),p(e,'mandatory_security_pass'),reasons(e)],
      'security-alerts':e=>[date(e.occurred_at),e.zone_id,e.device_id,e.packet_id,p(e,'routing_outcome'),num(p(e,'trust_score')),reasons(e)],
      rejections:e=>[date(e.occurred_at),e.zone_id,e.device_id,e.packet_id,p(e,'routing_outcome'),p(e,'mandatory_security_pass'),securityReason(e)],
    };
    if(route==='security-alerts'){
      wrap.append(c4RenderAlertExplorer(data.rows, alertFilters));
    }else if(route==='c4' || route==='rejections'){
      wrap.append(
        c4RenderEvidenceWorkspace(route, data.rows, alertFilters)
      );
    }else{
      wrap.append(section('Stored component event history','Read-only, newest first. Event IDs, timestamps and reason codes come from persisted component evidence, never browser guesses.',table(headings[route]||[],(data.rows||[]).map(mapper[route]||(()=>[])))));
    }
    if(route==='backup')wrap.append(note('Backup Pipe histories require independent packet provenance. A BACKUP_REQUEST is not proof of a successful physical response.'));
    if(route==='golden')wrap.append(note('Golden observations cannot replace raw immutable telemetry. A recovered/derived value must retain original source, observed time and provenance.'));
  }
  root.append(wrap);
}

export function renderEvidencePage(route){
  const root=h('div','evidence-root');
  const toolbar=h('div','evidence-toolbar');
  const content=h('div','evidence-result');
  const alertFilters = {
    device: '',
    packet: '',
    outcome: '',
    reason: '',
  };

  function setFilter(key,value){filters[key]=value;refresh();}
  toolbar.append(
    control('Period',[['24','Last 24h'],['168','Last 7d'],['720','Last 30d'],['2160','Last 90d']],filters.window_hours,v=>setFilter('window_hours',v)),
    control('Data origin',[['PHYSICAL_DEMO','Physical IoT'],['ALL','All origins (explicit)'],['EXTERNAL','External'],['SYNTHETIC','Synthetic'],['SIMULATED','Simulated']],filters.source,v=>setFilter('source',v))
  );
  const zone=h('input','evidence-select');zone.placeholder='All zones';zone.value=filters.zone;
  zone.setAttribute('aria-label','Zone ID: blank for all');
  zone.addEventListener('change',()=>setFilter('zone',zone.value.trim()));
  toolbar.append(h('label','evidence-filter',h('span','','Zone ID'),zone));
  const refreshButton=h('button','button button--subtle','Refresh actual records');
  refreshButton.addEventListener('click',refresh);
  toolbar.append(refreshButton);
  let pollTimer = null;
  if (['security', 'c4', 'security-alerts', 'rejections'].includes(route)) {
    const poll=h('button','button button--subtle','Enable 15s refresh');
    poll.setAttribute('aria-label','Toggle 15 second database polling; no automatic security decisions');
    poll.addEventListener('click',()=>{
      if(pollTimer){clearInterval(pollTimer);pollTimer=null;poll.textContent='Enable 15s refresh';}
      else {
        pollTimer=setInterval(()=>{
          if(!root.isConnected){clearInterval(pollTimer);pollTimer=null;return;}
          if (
            ['c4', 'security-alerts', 'rejections'].includes(route)
            && (
              content.contains(document.activeElement)
              || content.querySelector('details[open]')
            )
          ) return;
          if(document.visibilityState==='visible')refresh();
        },15000);
        poll.textContent='Pause 15s refresh';
        refresh();
      }
    });
    toolbar.append(poll);
  }
  c4StyleCoreEvidencePage(route, root, toolbar);
  root.append(toolbar,content);
  let requestId=0;
  async function refresh(){
    const myId=++requestId;
    content.replaceChildren(empty('Loading stored evidence','Reading the local database; no demonstration values are generated.'));
    try{
      const result=await getJson(endpoints.evidence(route,filters));
      if(myId!==requestId || !root.isConnected)return;
      content.replaceChildren();renderPage(content,route,result,alertFilters);
    }catch(e){if(myId===requestId && root.isConnected)content.replaceChildren(note(`Cannot read evidence: ${e.message}. Check migrations, GEONEX_OBSERVABILITY_DB_ENABLED and the local database.`,'notice--amber'));}
  }
  queueMicrotask(refresh);
  return root;
}
