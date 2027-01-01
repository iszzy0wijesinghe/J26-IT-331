import { ADMIN_PAGES, CUSTOMER_PAGES, PAGE_META } from './config.js';
import { getJson, endpoints } from './api.js';
import { renderEvidencePage, EVIDENCE_ROUTES } from './observability.js';
import { renderC3Dashboard } from '../admin/c3/dashboard.js';
import { renderC3ResearchDashboard } from '../admin/c3/research_dashboard.js';

const type = document.body.dataset.app === 'customer' ? 'customer' : 'admin';
const pages = type === 'admin' ? ADMIN_PAGES : CUSTOMER_PAGES;
const defaultPage = type === 'admin' ? 'overview' : 'home';
const state = { topology: null, modules: null, apiError: '', documentList: null, currentDoc: '', documentText: '', docError: '', search: '', currentModule: 'C1' };

function element(tag, cls = '', ...children) {
  const item = document.createElement(tag);
  if (cls) item.className = cls;
  for (const child of children.flat(Infinity)) {
    if (child == null) continue;
    item.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return item;
}
function link(label, href, cls = '') {
  const a = element('a', cls, label);
  a.href = href;
  return a;
}
function button(label, fn, cls = 'button') {
  const b = element('button', cls, label);
  b.type = 'button';
  b.addEventListener('click', fn);
  return b;
}
function pill(label, kind = 'neutral') { return element('span', `pill pill--${kind}`, label); }
function heading(title, summary, owner) {
  return element('div', 'page-head',
    element('div', '', element('div', 'eyebrow', `WORKSTREAM · ${owner}`), element('h1', '', title), element('p', 'page-subtitle', summary)),
    pill('DEVELOPMENT PREVIEW', 'info'));
}
function panel(title, description, child, className = '') {
  return element('section', `panel ${className}`, element('h2', '', title), description ? element('p', 'muted', description) : null, child);
}
function muted(text) { return element('p', 'muted', text); }
function emptyState(title, message) {
  return element('div', 'empty-state', element('div', 'empty-icon', '◌'), element('h3', '', title), muted(message));
}
function badgeForStatus(code) {
  const map = { PLANNED: 'neutral', BUILT_UNVERIFIED: 'amber', VERIFIED: 'green' };
  return pill(code.replaceAll('_', ' '), map[code] || 'neutral');
}
function dataTable(headers, rows) {
  const table = element('table', 'data-table');
  const thead = element('thead');
  thead.append(element('tr', '', headers.map(h => element('th', '', h))));
  table.append(thead);
  const tbody = element('tbody');
  for (const row of rows) tbody.append(element('tr', '', row.map(value => element('td', '', value))));
  table.append(tbody);
  return element('div', 'table-wrap', table);
}
function getZones() { return state.topology?.data?.zones ?? []; }
function renderInfoChips(values) { return element('div', 'chip-row', values.map(x => pill(x))); }

function renderOverview() {
  const zones = getZones();
  const primary = zones.reduce((sum,z) => sum + z.pipes.filter(p => p.kind !== 'BACKUP').length, 0);
  const backup = zones.reduce((sum,z) => sum + z.pipes.filter(p => p.kind === 'BACKUP').length, 0);
  const built = zones.filter(z => z.build_status !== 'PLANNED').length;
  const intro = element('div', 'hero',
    element('div', 'hero-copy', element('span', 'hero-label', 'GEONEX CONTROL WORKSPACE'),
      element('h2', '', 'Research-ready. Evidence first.'),
      element('p', '', 'One shared platform for the two-arm IoT demonstration, C1–C4 intelligence and accountable operations. No live hazard status is presented in this bootstrap.')),
    element('div', 'hero-mark', 'GN'));
  const cards = element('div', 'metrics', [
    ['Monitoring zones', zones.length || '—', 'Demo configuration'],
    ['Reported built arms', state.topology ? built : '—', 'Not independently verified'],
    ['Primary pipe links', state.topology ? primary : '—', 'Wired UART planned'],
    ['Independent backups', state.topology ? backup : '—', 'Direct bidirectional LoRa planned'],
  ].map(([title,note,sub]) => element('div', 'metric', element('span', '', title), element('strong', '', note), element('small', '', sub))));
  const pipeline = element('div', 'pipeline', ['C4 Trust', 'C1 Credibility', 'C2 Diagnosis', 'Golden Timeline', 'C3 Forecast', 'Decision Engine'].map((n,i)=>element('div','pipeline-step',element('span','step-index',String(i+1).padStart(2,'0')),element('strong','',n))));
  const bottom = element('div', 'two-column',
    panel('Research pipeline', 'Planned integration sequence; model implementations are owned by the component teams.', pipeline),
    panel('Release boundary', 'Training jobs and champion promotion will be separate from real-time inference.', element('div','status-list',
      element('div','status-line',element('span','','Live telemetry'),pill('NOT CONNECTED')),
      element('div','status-line',element('span','','Risk model'),pill('NOT VALIDATED')),
      element('div','status-line',element('span','','Physical Arm 02'),pill('PLANNED','amber')),
      link('Browse architecture and MD files', '#docs', 'text-link'))));
  return element('div','page-content',intro,cards,bottom);
}
function renderSites() {
  if (!state.topology) return emptyState('Topology not available', 'Start the local API bootstrap to read the two-arm design fixture.');
  const cards = getZones().map(zone => {
    const items = zone.pipes.map(p => element('div','device-mini',element('span','device-dot',p.kind==='BACKUP'?'◉':'●'),element('span','',p.device_id),pill(p.transport==='UART'?'UART':'LoRa')));
    return panel(zone.zone_id, 'One registered monitoring zone with separate evidence and operating-mode history.',
      element('div','site-details',element('div','status-line',element('strong','',zone.hub.device_id),badgeForStatus(zone.build_status)),element('div','device-list',items)),'site-card');
  });
  return element('div','page-content',panel('Configured demonstration topology','Fixture describes intent; not actual device connectivity.', element('div','two-column',cards)),
    panel('Site registration contract','Core must register installation coordinates, sensor depth, calibrated sensor capabilities and approved site boundaries.',
      renderInfoChips(['zone_id', 'hub_id', 'installation_coordinates', 'sensor_instance_id', 'calibration_version', 'approved_area_version'])));
}
function renderDevices() {
  const rows=[];
  for(const zone of getZones()) {
    rows.push([zone.hub.device_id,zone.zone_id,'Centralized hub', 'LoRa TX/RX',badgeForStatus(zone.build_status)]);
    for (const pipe of zone.pipes) rows.push([pipe.device_id,zone.zone_id,pipe.kind.replaceAll('_',' '),pipe.transport==='UART'?'UART TX/RX':'Independent LoRa TX/RX',badgeForStatus(zone.build_status)]);
  }
  return element('div','page-content', panel('Device inventory','Read-only design fixture; enrollment, provisioning and calibration APIs still need implementation.',
    rows.length ? dataTable(['Device ID','Zone','Type','Transport','Build status'],rows) : emptyState('No fixture data','Topology API unavailable.')),
    panel('Device data contract','Every registered sensor requires stable identity, source timestamp, units, validity flags and calibration provenance.',
      renderInfoChips(['device_id','zone_id','hub_id','sensor_instance_id','observed_at','applied_mode','sequence_no','auth_tag'])));
}
function renderMonitoring() {
  return element('div','page-content',panel('Live telemetry','No physical telemetry ingestion is connected to this UI yet.',emptyState('Awaiting sensor-stream integration','Never interpret an unavailable measurement as zero or safe. Core/IoT will connect UART/LoRa acquisition and calibrated measurements here.')),
  panel('Sensor families in scope','Catalog references the agreed hardware design; availability varies by pipe type.',renderInfoChips(['Soil moisture','Rainfall','Tilt','Vibration','FSR','Temperature','Humidity','Pressure','Voltage/current'])));
}
let currentC3View = 'research';

function renderForecasts() {
  const root = element(
    'div',
    'page-content'
  );

  const tabs = element(
    'div',
    'c3-view-tabs'
  );

  const content = element(
    'div',
    'page-content'
  );

  const views = [
    {
      id: 'research',
      label: 'Research Dashboard',
      render: renderC3ResearchDashboard,
    },
    {
      id: 'operational',
      label: 'Operational Dashboard',
      render: renderC3Dashboard,
    },
  ];

  function updateView() {
    tabs.replaceChildren();

    for (const view of views) {
      const active =
        currentC3View === view.id;

      const tab = button(
        view.label,

        () => {
          if (currentC3View === view.id) {
            return;
          }

          currentC3View = view.id;

          updateView();
        },

        active
          ? 'tab tab--active'
          : 'tab'
      );

      tab.setAttribute(
        'aria-pressed',
        String(active)
      );

      tabs.append(tab);
    }

    const selected = views.find(
      view => view.id === currentC3View
    );

    content.replaceChildren(
      selected.render()
    );
  }

  root.append(
    tabs,
    content
  );

  updateView();

  return root;
}
const modelCandidates = {
  C1: ['Multiclass XGBoost (initial candidate)','Random Forest','LightGBM','Physical/statistical baselines'],
  C2: ['Mode-aware deterministic monitor','Random Forest diagnosis','XGBoost diagnosis challenger','Safe deterministic recovery'],
  C3: ['Persistence and tree forecast baselines','Standard GRU','Time-Aware GRU','GRU-D','Calibrated hazard-risk candidate'],
  C4: ['Mandatory cryptographic verification','Existing Random Forest candidate','XGBoost challenger','Isolation Forest optional baseline'],
};
function renderModels() {
  const tabs=element('div','tab-row',Object.keys(modelCandidates).map(k=>button(k,()=>{state.currentModule=k;renderContent();},`tab ${state.currentModule===k?'tab--active':''}`)));
  return element('div','page-content',element('div','notice','Candidate algorithms are research proposals, not approved champions or trained models.'),
    panel('Component candidate comparison','Training workers will publish versioned runs and evaluation reports to the model registry.',element('div','model-detail',tabs,
      dataTable(['Candidate / method','Status'],modelCandidates[state.currentModule].map(n=>[n,pill('NOT TRAINED')])))),
    panel('Champion release process','Do not promote experimental model weights directly into live hazard decisions.',
      renderInfoChips(['Dataset audit','Leakage-safe split','Baselines','Evaluation','Calibration','Approval','Staging','Rollback'])));
}
function renderIncidents() {
  return element('div','page-content',panel('Incident state and mode authority','No real incident controls are exposed from the bootstrap dashboard.',
    emptyState('No incident service connected','Confirmation, escalation and clearance must be handled by authorized Decision Engine workflows with safety policy and audit trails.')),
    panel('Minimum safety invariants','Data gaps, rejected packets and expired forecast windows must not silently result in an all-clear.',renderInfoChips(['UNKNOWN ≠ SAFE','Authorized clearance','Command ACKs','Policy version','Zone isolation'])));
}
function renderUsers() {
  return element('div','page-content',element('div','notice notice--amber','This UI has no login or authorization yet. It is strictly loopback-only and disabled unless explicitly enabled.'),
    panel('Proposed role & resource policy','Permission lists are design requirements, not active access grants.',
      dataTable(['Resource','Example authorized actions'],[
        ['Sites / devices','create, read, update, deactivate, approve location'],
        ['Model registry','view experiments, approve, promote, rollback'],
        ['Incidents','read, acknowledge, escalate, authorize clearance'],
        ['Customers','register, verify location, update scoped details'],
        ['Audit logs','read scoped records and export; no arbitrary deletion'],
      ])),
    panel('Next implementation owner','Core Backend must implement authenticated identity, backend RBAC, zone scoping, MFA and audited permission checks before any production deployment.',muted('A hidden button is not an authorization control.')));
}
function renderCustomers() {
  return element('div','page-content',panel('Customer onboarding and verified properties','Android Survey App will submit customer and device installation locations through the VPS.',
    emptyState('Customer registry not connected','No customer coordinates or identifying data are included in the starter.')),panel('Proposed data custody','VPS owns customer/property identities and reviewed locations; local AI receives authorized, versioned operational copies.',
      renderInfoChips(['Survey drafts','GPS accuracy','Review/approval','Property revisions','Outbox/inbox sync'])));
}
function renderCommunications() {
  return element('div','page-content',panel('Notification pipeline','SMS/email delivery needs provider configuration and durable send logs.',
    emptyState('No SMS or email provider configured','No customer-facing messages will be sent by the bootstrap UI.')),
    panel('Delivery evidence','Proposed: authenticated alert approval → deduplicated recipient selection → durable outbox → delivery receipt.',renderInfoChips(['recipient_scope','alert_version','provider_status','retry_count','delivery_time','audit_id'])));
}
function renderAudit() {
  return element('div','page-content',panel('Audit and provenance','No live access or device event log is displayed in this local preview.',
    emptyState('Audit backend not connected','Audit events require a tamper-evident server-side store, strict access controls and retention policy.')),
    panel('Required recorded actions','The Core backend will store user, firmware, device, model promotion, customer location and incident history.',renderInfoChips(['actor','operation','resource','timestamp','before/after','correlation_id'])));
}
function renderCustomerHome() {
  return element('div','page-content',element('div','hero hero--customer',element('div','hero-copy',element('span','hero-label','CUSTOMER PORTAL FOUNDATION'),element('h2','','Stay informed, with verified information.'),element('p','','Your properties and localized forecast information will appear after secure enrollment, location verification and authorized data integration.'))),
    element('div','metrics metrics--customer',[
      ['Risk status','UNAVAILABLE','No validated live forecast'],
      ['My properties','NOT LINKED','Secure enrollment pending'],
      ['Warnings','NOT CONNECTED','No alert service connected'],
    ].map(([a,b,c])=>element('div','metric',element('span','',a),element('strong','',b),element('small','',c)))),
    panel('About GeoNex','This page intentionally does not claim that any property is safe when a forecast is missing.',emptyState('Property enrollment pending','Your personal dashboard will show approved properties, current observation quality, future risk timelines and available guidance.')));
}
function renderCustomerPredictions() {
  return element('div','page-content',element('div','notice notice--amber','Risk forecast is unavailable. This does not mean your property is safe.'),
    panel('Forecast timeline','Future sensor trajectories and verified-scope landslide risk, once connected.',emptyState('No verified risk timeline','Risk forecasts require site-specific support, C3 validation and an associated verified property.')));
}
function renderCustomerWarnings() {return element('div','page-content',panel('Alerts and instructions','Warnings will use reviewed exposure-area and recipient matching, with uncertainty-aware safeguards.',emptyState('Message history not connected','No real notification results are available in this preview.')));}
function renderCustomerProperties() {return element('div','page-content',panel('My verified properties','Location changes require review before replacing authoritative alert-targeting coordinates.',emptyState('Property records not linked','Surveyors will register properties using the Android app; customers can submit correction requests.')));}
function renderCustomerProfile() {return element('div','page-content',panel('Account profile','A secure authentication and account update service must be implemented before editing personal data.',emptyState('Sign-in not connected','This developer preview contains no real accounts, contacts or property locations.')));}

function renderDocs() {
  const root=element('div','page-content');
  if(state.documentList===null) {
    root.append(panel('Repository Markdown library','Loading docs from the development-only, read-only API...',emptyState('Loading document catalog','If the API is disabled, run the preview service locally.')));
    loadDocuments();
    return root;
  }
  if(state.docError && !state.documentList.length) return element('div','page-content',panel('Project Markdown files',state.docError,emptyState('Documents unavailable','Only the loopback development API exposes read-only files.')));
  const matching=state.documentList.filter(d=>(d.id+' '+d.title).toLowerCase().includes(state.search.toLowerCase()));
  const input=element('input','search-input'); input.placeholder='Search Markdown files…';input.value=state.search;input.setAttribute('aria-label','Search repository docs');
  input.addEventListener('input',()=>{state.search=input.value;renderContent('search');});
  const docsList=element('div','docs-list',matching.map(d=>button(`${d.title}  ·  ${d.group}`,()=>openDocument(d.id),`doc-item ${state.currentDoc===d.id?'doc-item--active':''}`)));
  const viewer=element('div','doc-viewer');
  if(state.currentDoc) {
    viewer.append(element('div','doc-head',element('strong','',state.currentDoc),button('Copy MD',()=>navigator.clipboard?.writeText(state.documentText),'button button--subtle')));
    viewer.append(element('pre','markdown-source',state.documentText || 'Loading document…'));
  } else viewer.append(emptyState('Choose a document','Select a file to read the exact Markdown content tracked in this repository.'));
  root.append(panel('Project Markdown library','Versioned repository documents, read-only. No filesystem upload or editing capability is enabled.',
    element('div','docs-layout',element('div','docs-sidebar',input,docsList),viewer)));
  return root;
}
async function loadDocuments(){
  try {
    const data=await getJson(endpoints.docs);
    state.documentList=data.documents;
    state.docError='';
    if(state.documentList.length && !state.currentDoc) await openDocument(state.documentList[0].id);
    else renderContent();
  }catch(err){state.docError=String(err.message);state.documentList=[];renderContent();}
}
async function openDocument(id) {
  state.currentDoc=id;state.documentText='';renderContent();
  try{
    const data=await getJson(endpoints.doc(id));
    if(state.currentDoc===id){state.documentText=data.markdown;state.docError='';renderContent();}
  } catch(err){if(state.currentDoc===id){state.documentText=`Could not load document: ${err.message}`;renderContent();}}
}

const renderers={overview:renderOverview,sites:renderSites,devices:renderDevices,monitoring:renderMonitoring,forecasts:renderForecasts,models:renderModels,incidents:renderIncidents,users:renderUsers,customers:renderCustomers,communications:renderCommunications,audit:renderAudit,docs:renderDocs,home:renderCustomerHome,predictions:renderCustomerPredictions,warnings:renderCustomerWarnings,properties:renderCustomerProperties,profile:renderCustomerProfile};
function currentRoute() {const target=location.hash.slice(1);return pages.some(p=>p.id===target)?target:defaultPage;}
let contentSlot;
function renderContent(focus) {
  if(!contentSlot) return;
  const route=currentRoute();
  contentSlot.replaceChildren(heading(...PAGE_META[route]),EVIDENCE_ROUTES.has(route) ? renderEvidencePage(route) : (renderers[route] || renderOverview)());
  for(const a of document.querySelectorAll('.nav-link')) {
    const active=a.getAttribute('href')==='#'+route;
    a.classList.toggle('nav-link--active',active);
    if(active)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');
  }
  if(focus==='search'){
    const input=contentSlot.querySelector('.search-input');
    if(input){input.focus();input.setSelectionRange(input.value.length,input.value.length);}
  }
}
function mount() {
  const root=document.getElementById('app');
  const layout=element('div','app-shell');
  const sidebar=element('aside','sidebar');
  sidebar.append(element('div','brand',element('div','brand-symbol','G'),element('div','',element('strong','','GeoNex'),element('small','',type==='admin'?'OPERATIONS CONSOLE':'CUSTOMER PORTAL'))));
  const nav=element('nav','sidebar-nav');nav.setAttribute('aria-label','Primary navigation');
  let lastGroup='';
  for(const page of pages) {
    if(page.group!==lastGroup){nav.append(element('div','nav-heading',page.group));lastGroup=page.group;}
    const a=link(element('span','nav-icon',page.icon), '#'+page.id,'nav-link');
    a.append(element('span','',page.label));
    a.addEventListener('click',()=>sidebar.classList.remove('sidebar--open'));
    nav.append(a);
  }
  sidebar.append(nav,element('div','sidebar-foot',element('span','status-dot'), 'DEVELOPER VIEW · PROVENANCE REQUIRED'));
  const main=element('main','main');
  const menu=button('☰',()=>sidebar.classList.toggle('sidebar--open'),'menu-trigger');menu.setAttribute('aria-label','Toggle menu');
  const toolbar=element('div','toolbar',menu,element('div','toolbar-title',type==='admin'?'GeoNex / Administration':'GeoNex / Customer Portal'),
    link(type==='admin'?'Customer preview ↗':'Admin preview ↗',type==='admin'?'/ui/customer/':'/ui/admin/','switch-link'));
  contentSlot=element('div','content-slot');
  const footer=element('footer','footer','GeoNex J26-IT-331 · Developer-only local preview · No verified hazard guidance');
  main.append(toolbar,element('div','preview-ribbon','LOCAL DEVELOPMENT PREVIEW — evidence pages read stored DB rows only when explicitly enabled; no production controls or customer accounts'),contentSlot,footer);
  layout.append(sidebar,main);root.replaceChildren(layout);
  window.addEventListener('hashchange',()=>{renderContent();window.scrollTo(0,0);});
  renderContent();
}
async function init(){
  mount();
  if(type==='admin'){
    try{
      const [topology,modules]=await Promise.all([getJson(endpoints.topology),getJson(endpoints.modules)]);
      state.topology=topology;state.modules=modules;
    }catch(err){state.apiError=String(err.message);}
    renderContent();
  }
}
init();
