let homeActive=true,homeMenuTrigger=null,homeDeleteTarget=null,homeExportMode=false,homeAllSelected=false,homeSelectingAll=false;
const homeExportSelection=new Map();
const HomeGlyphs={
 export:'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15V3m-5 5 5-5 5 5M4 15v6h16v-6"/></svg>',
 computer:'<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="1"/><path d="M8 21h8m-4-5v5"/></svg>',
 cloud:'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 18a4 4 0 0 1-.3-8A6.5 6.5 0 0 1 18 8a5 5 0 0 1 0 10Z"/></svg>',
 star:'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 2 3 6 7 1-5 5 1 8-6-4-6 4 1-8-5-5 7-1Z"/></svg>',
 remove:'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7"/></svg>'
};
function updateHomeLive(){
 if(!$('home-live-entry'))return;
 const browser=!!globalThis.VertexBrowser?.enabled,online=!browser&&liveConnection().online;
 $('home-live-entry').dataset.online=String(online||browser);
 setViewText('home-live-title',browser?'LIVE DEMO':online?'LIVE':'OFFLINE');
 const simMode=latest?.activeSim||latest?.simMode||'fh6';
 const waitingText=simMode==='iracing'?'Esperando señal de iRacing':simMode==='auto'?'Esperando señal de Forza o iRacing':'Esperando señal de Forza';
 const connectedText=simMode==='iracing'?'iRacing conectado.':'Forza conectado.';
 renderLiveVehicle('home-live-description',online,browser?'Prueba la telemetría en tiempo real con un 2022 Toyota GR86. Para capturar tus carreras usa VertexConnect en Windows.':online?liveCarMemory?.name||connectedText:waitingText);
 const enter=$('home-live-entry').querySelector('.home-enter');
 if(enter)enter.firstChild.textContent=browser?'PROBAR TELEMETRÍA EN TIEMPO REAL ':'ENTRAR AL TABLERO ';
 $('home-live-entry').setAttribute('aria-label',browser?'Probar telemetría en tiempo real demo':online?'Entrar a LIVE, simulador conectado':'Entrar al tablero, OFFLINE');
}
function openHome(){
 globalThis.VertexMobileFocus?.exit?.(false);
 globalThis.VertexBrowser?.stopLiveDemo?.();
 openLiveView();homeActive=true;revSweepState=null;
 document.body.classList.add('home-view');$('lab-home').hidden=false;
 $('workspace').hidden=true;$('live-workspace').hidden=true;$('player').hidden=true;
 history.replaceState(null,'','#home');closeHomeMenus();updateHomeLive();HomeLibrary.render(true);
}
let homeBackdropTimer=null;
function homeBackdrop(){
 let el=$('home-popover-backdrop');
 if(!el){
  el=document.createElement('div');
  el.id='home-popover-backdrop';
  el.className='home-popover-backdrop';
  el.setAttribute('aria-hidden','true');
  el.hidden=true;
  el.addEventListener('pointerdown',event=>{event.stopPropagation();});
  el.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();closeHomeMenus();});
  document.body.append(el);
 }
 return el;
}
function setHomeBackdrop(open){
 if(open&&!matchMedia('(max-width:600px)').matches)return;
 const el=$('home-popover-backdrop')||(open?homeBackdrop():null);
 if(!el)return;
 clearTimeout(homeBackdropTimer);
 if(open){
  el.hidden=false;
  requestAnimationFrame(()=>{if(!el.hidden)el.classList.add('is-open');});
 }else{
  el.classList.remove('is-open');
  homeBackdropTimer=setTimeout(()=>{el.hidden=true;},200);
 }
}
function closeHomeMenus(){
 for(const [panelId,triggerId] of [['home-cloud-menu','home-cloud-trigger'],['home-profile-menu','home-account-trigger'],['home-import-menu','home-import'],['home-row-menu',homeMenuTrigger]]){
  const panel=$(panelId),trigger=triggerId&&$(triggerId);
  if(trigger)setHeaderDrop(panelId,triggerId,false);else if(panel){panel.classList.remove('is-open');panel.inert=true;panel.hidden=true;}
 }
 setHomeBackdrop(false);
}
function positionHomeMenu(panel,trigger){
 const rect=trigger.getBoundingClientRect(),width=panel.offsetWidth||312,height=panel.offsetHeight;
 panel.style.left=Math.max(12,Math.min(innerWidth-width-12,rect.right-width))+'px';
 panel.style.top=Math.max(12,rect.bottom+height+12>innerHeight?rect.top-height-8:rect.bottom+8)+'px';
 setHomeBackdrop(true);
}
function openHomeSessionMenu(item,trigger){
 const open=trigger.getAttribute('aria-expanded')!=='true';closeHomeMenus();if(!open)return;
 homeMenuTrigger=trigger.id;
 const menu=$('home-row-menu');menu.replaceChildren();
 const caption=document.createElement('span');caption.className='home-menu-caption';caption.textContent='OPCIONES DE SESIÓN';menu.append(caption);
 const cloudState=globalThis.VertexCloud?.actionState?.();
 const baseActions=VertexHomeModel.actions(item,latest?.recording,cloudState);
 for(const option of [...baseActions.slice(0,1),{key:'export',label:'Exportar sesión',enabled:VertexHomeModel.availability(item).local&&item.id!==latest?.recording},...baseActions.slice(1)]){
  const button=document.createElement('button');button.disabled=!option.enabled;
  if(option.danger)button.classList.add('danger-action');
  button.innerHTML=option.key==='export'?HomeGlyphs.export:option.key==='favorite'?HomeGlyphs.star:option.key.startsWith('delete')?HomeGlyphs.remove:HomeGlyphs.cloud;
  const text=document.createElement('span');text.textContent=option.label;
  if(option.soon){const note=document.createElement('small');note.textContent='Conecta Google Drive';text.append(note);}
  button.append(text);
  if(option.key==='export')button.onclick=action(async()=>{await exportLibrarySessions([item]);});
  if(option.key==='sync')button.onclick=action(async()=>{closeHomeMenus();$('message').textContent='Subiendo sesión a Google Drive…';await VertexCloud.syncSession(item.id);});
  if(option.key==='download')button.onclick=action(async()=>{closeHomeMenus();$('message').textContent='Descargando sesión desde Google Drive…';await VertexCloud.downloadSession(item.id);});
  if(option.key==='favorite')button.onclick=action(async()=>{closeHomeMenus();const result=await api('feature/'+item.id,{featured:!item.featured});item.featured=result.featured;HomeLibrary.changed(item);$('home-settings-'+item.id)?.focus({preventScroll:true});});
  if(option.key==='delete-local'||option.key==='delete-cloud'||option.key==='delete-all')button.onclick=()=>{
   closeHomeMenus();homeDeleteTarget={item,scope:option.key};
   const browser=!!globalThis.VertexBrowser?.enabled,avail=VertexHomeModel.availability(item);
   $('home-delete-title').textContent=option.key==='delete-all'?'¿Eliminar definitivamente?':option.key==='delete-cloud'?'¿Eliminar de Google Drive?':'¿Eliminar de este dispositivo?';
   $('home-delete-description').textContent=item.name||item.carName||'Sesión';
   if(option.key==='delete-cloud'){
    $('home-delete-warning').textContent=avail.local?'Se eliminará únicamente el respaldo en Google Drive. Tu copia local en este dispositivo se conserva.':'Se eliminará el respaldo en Google Drive. Esta sesión no está descargada en este dispositivo y esta acción no se puede deshacer.';
    $('home-delete-confirm').textContent='Eliminar de Google Drive';
   }else if(option.key==='delete-all'&&avail.cloud){
    $('home-delete-warning').textContent='Se eliminarán definitivamente tanto la copia en este dispositivo como el respaldo en Google Drive. Esta acción no se puede deshacer.';
    $('home-delete-confirm').textContent='Eliminar de todos lados';
   }else if(avail.cloud){
    $('home-delete-warning').textContent='Se eliminará únicamente la copia local en este dispositivo para liberar espacio. Tu respaldo en Google Drive se conserva y podrás seguir viéndolo en streaming o descargarlo de nuevo.';
    $('home-delete-confirm').textContent='Eliminar copia local';
   }else{
    $('home-delete-warning').textContent=browser?'Se eliminará la copia guardada por VertexLab y su registro en la biblioteca. El archivo .vrtx original que importaste se conserva. No hay un respaldo en Google Drive.':'Se eliminarán la telemetría y el video asociados a esta sesión. No hay un respaldo en Google Drive. Esta acción no se puede deshacer.';
    $('home-delete-confirm').textContent=browser?'Eliminar copia local':'Eliminar sesión y video';
   }
   $('home-delete-error').hidden=true;$('home-delete-dialog').showModal();$('home-delete-cancel').focus();
  };
  menu.append(button);
 }
 setHeaderDrop('home-row-menu',trigger.id,true);positionHomeMenu(menu,trigger);
}
function applyCloudProgress(status,item){
 const job=globalThis.VertexCloud?.jobFor?.(item.id);
 const state=VertexHomeModel.availability(item);
 if(job){
  const pct=Math.max(0,Math.min(100,Math.round(job.percent||0)));
  const r=10,c=2*Math.PI*r,offset=c*(1-pct/100);
  status.classList.add('is-syncing');
  status.classList.remove('available');
  status.innerHTML=`<svg class="cloud-progress-ring" viewBox="0 0 26 26" aria-hidden="true"><circle class="ring-track" cx="13" cy="13" r="${r}"/><circle class="ring-fill" cx="13" cy="13" r="${r}" stroke-dasharray="${c.toFixed(2)}" stroke-dashoffset="${offset.toFixed(2)}"/></svg><b class="cloud-progress-pct">${pct}</b>`;
  const label=`${job.phase||'Sincronizando'} · ${pct}%`;
  status.setAttribute('aria-label',label);status.title=label;
 }else{
  status.classList.remove('is-syncing');
  status.innerHTML=HomeGlyphs.cloud;
  status.classList.toggle('available',state.cloud);
  const label=state.cloud?'Respaldada en Google Drive':'Sin respaldo en Google Drive';
  status.setAttribute('aria-label',label);status.title=label;
 }
}
function createAvailability(item){
  const availability=document.createElement('div');availability.className='home-availability';
  if(item.demo){
   const badge=document.createElement('span');badge.className='home-demo-pill';badge.textContent='DEMO';badge.setAttribute('aria-label','Sesión demo precargada');badge.title='Sesión demo precargada · solo lectura';
   availability.append(badge);return availability;
  }
  const state=VertexHomeModel.availability(item);
  for(const [key,icon,active,label] of [['local',HomeGlyphs.computer,state.local,state.temporary?'Disponible temporalmente en este dispositivo':'Disponible en este dispositivo'],['cloud',HomeGlyphs.cloud,state.cloud,'Respaldada en Google Drive']]){
   const status=document.createElement('span');status.dataset.storage=key;status.setAttribute('role','img');
   if(key==='cloud'){applyCloudProgress(status,item);}
   else{status.innerHTML=icon;status.classList.toggle('available',active);status.setAttribute('aria-label',active?label:'No disponible en este dispositivo');status.title=status.getAttribute('aria-label');}
   availability.append(status);
  }
 return availability;
}
const HomeLibrary=(()=>{
 const ROW=112,PAGE=48;
 let items=[],total=null,nextOffset=0,pending=null,generation=0,failed=false,renderKey='',scheduled=false,pickerLimit=12;
 let simFilter='all',availableSims=[],simCounts={};
 const cards=new Map();
 const expandedGroups=new Map();
 function formatGroupWhen(sec){
  if(!Number.isFinite(sec)||sec<=0)return '';
  const d=new Date(sec*1000);
  const day=d.toLocaleDateString('es-MX',{day:'2-digit',month:'short'}).replace('.','');
  const clk=d.toLocaleTimeString('es-MX',{hour:'numeric',minute:'2-digit',hour12:true}).replace(/\s*([ap])\.?\s*m\.?/i,(_,p)=>` ${p.toLowerCase()}m`);
  return `${day} · ${clk}`;
 }
 function formatPhaseClock(sec){
  if(!Number.isFinite(sec)||sec<=0)return '';
  const mins=Math.floor(sec/60),rem=Math.round(sec%60);
  if(mins>=60){const h=Math.floor(mins/60),m=mins%60;return m?`${h}h ${m}m`:`${h}h`;}
  return mins?`${mins}m ${String(rem).padStart(2,'0')}s`:`${rem}s`;
 }
 function formatCompactLap(ms){
  if(!Number.isFinite(ms)||ms<=0)return null;
  const m=Math.floor(ms/60000),s=((ms%60000)/1000).toFixed(3).padStart(6,'0');
  return `${m}:${s}`;
 }
 function visiblePicker(){return !$('session-picker').hidden&&!$('session-picker').inert;}
 function renderPicker(){renderPickerSessions(items.slice(0,pickerLimit));$('picker-count').textContent=total??items.length;}
 function renderSimFilter(){
  const host=$('home-sim-filter');
  if(!host)return;
  const show=availableSims.length>=2;
  host.hidden=!show;
  if(!show){host.replaceChildren();return;}
  const totalAll=Object.values(simCounts).reduce((sum,n)=>sum+(Number(n)||0),0);
  const options=[
   {key:'all',label:'Todos',count:totalAll},
   ...availableSims.map(key=>({key,label:VertexHomeModel.simDisplayName(key),count:simCounts[key]||0}))
  ];
  host.replaceChildren();
  for(const opt of options){
   const btn=document.createElement('button');
   btn.type='button';
   btn.className='home-sim-tab';
   btn.setAttribute('role','tab');
   btn.setAttribute('aria-selected',String(simFilter===opt.key));
   btn.dataset.sim=opt.key;
   const label=document.createElement('span');label.textContent=opt.label;
   const count=document.createElement('small');count.textContent=String(opt.count);
   btn.append(label,count);
   btn.onclick=()=>setSimFilter(opt.key);
   host.append(btn);
  }
 }
 function setSimFilter(next){
  const normalized=next==='iracing'||next==='fh6'?next:'all';
  if(normalized===simFilter)return;
  simFilter=normalized;
  renderSimFilter();
  refresh();
 }
 function currentSimFilter(){return simFilter;}
 function changed(item){const index=items.findIndex(row=>row.id===item.id);if(index>=0)items[index]=item;cards.delete(item.id);render(true);if(visiblePicker())renderPicker();}
 function removed(id){
  homeExportSelection.delete(id);syncHomeExportControls();
  const index=items.findIndex(item=>item.id===id);if(index<0)return;
  const removedSim=VertexHomeModel.sessionSim(items[index]);
  items.splice(index,1);cards.delete(id);total=Math.max(0,(total||0)-1);
  if(nextOffset!==null)nextOffset=Math.max(0,nextOffset-1);
  if(simCounts[removedSim]>0){
   simCounts[removedSim]--;
   availableSims=['iracing','fh6'].filter(key=>(simCounts[key]||0)>0);
   if(availableSims.length<2&&simFilter!=='all'){simFilter='all';renderSimFilter();refresh();return;}
   renderSimFilter();
  }
  render(true);if(visiblePicker())renderPicker();if(!items.length&&nextOffset!==null)loadMore();
 }
 function row(item,index){
  let card=cards.get(item.id);if(card){syncHomeExportRow(card,item);return card;}
  card=document.createElement('article');card.className='home-session-row'+(item.featured?' is-featured':'')+(item.demo?' is-demo':'');card.setAttribute('role','listitem');card.dataset.id=item.id;
  const button=createSessionButton(item);button.className='home-session-main';button.id='home-open-'+item.id;button.title=item.name||item.carName;button.setAttribute('aria-label','Analizar '+(item.name||item.carName));
  button.onclick=action(async()=>{if(homeExportMode){if(!item.demo)toggleHomeExport(item);return;}button.disabled=true;closeHomeMenus();try{await transitionView(()=>load(item.id));}finally{button.disabled=false;}});
  const availability=createAvailability(item);
  const gear=document.createElement('button');gear.id='home-settings-'+item.id;gear.className='home-row-settings';gear.innerHTML=$('settings-toggle').innerHTML;
  gear.setAttribute('aria-label','Opciones de '+(item.name||item.carName));gear.setAttribute('aria-expanded','false');gear.setAttribute('aria-controls','home-row-menu');gear.onclick=()=>openHomeSessionMenu(item,gear);
  if(item.demo)gear.hidden=true;
  const check=document.createElement('input');check.type='checkbox';check.className='home-export-check';check.setAttribute('aria-label','Seleccionar '+(item.name||item.carName)+' para exportar');check.onchange=()=>toggleHomeExport(item,check.checked);card.append(check,button,availability,gear);syncHomeExportRow(card,item);cards.set(item.id,card);return card;
 }
 function renderPhaseRow(phaseEntry){
  const {item,phase,label}=phaseEntry;
  const rowEl=document.createElement('div');
  rowEl.className=`home-race-phase-item is-${phase}`+(item.featured?' is-featured':'');
  rowEl.dataset.id=item.id;

  const check=document.createElement('input');
  check.type='checkbox';
  check.className='home-export-check';
  check.setAttribute('aria-label','Seleccionar '+(item.name||item.carName)+' para exportar');
  check.onchange=()=>toggleHomeExport(item,check.checked);

  const btn=document.createElement('button');
  btn.type='button';
  btn.className='home-phase-btn';
  btn.id='home-open-'+item.id;
  btn.onclick=action(async()=>{if(homeExportMode){if(!item.demo)toggleHomeExport(item);return;}btn.disabled=true;closeHomeMenus();try{await transitionView(()=>load(item.id));}finally{btn.disabled=false;}});

  const left=document.createElement('span');left.className='home-phase-left';
  const tag=document.createElement('span');tag.className=`home-phase-pill is-${phase}`;tag.textContent=label;
  const metaCopy=document.createElement('span');metaCopy.className='home-phase-meta';
  const parts=[];
  const dur=formatPhaseClock(item.duration);
  if(dur)parts.push(dur);
  if(Number.isFinite(item.lapCount))parts.push(`${item.lapCount} ${item.lapCount===1?'vta':'vtas'}`);
  metaCopy.textContent=parts.join(' · ')||'Stint';
  left.append(tag,metaCopy);

  const right=document.createElement('span');right.className='home-phase-right';
  const bestStr=formatCompactLap(item.bestMs);
  if(bestStr){
   const bestEl=document.createElement('strong');bestEl.className='home-phase-best';bestEl.textContent=bestStr;
   right.append(bestEl);
  }
  const arrow=document.createElement('span');arrow.className='home-phase-open';arrow.textContent='Abrir →';
  right.append(arrow);
  btn.append(left,right);

  const availability=createAvailability(item);
  const gear=document.createElement('button');
  gear.id='home-settings-'+item.id;
  gear.className='home-row-settings';
  gear.innerHTML=$('settings-toggle').innerHTML;
  gear.setAttribute('aria-label','Opciones de '+(item.name||item.carName));
  gear.setAttribute('aria-expanded','false');
  gear.setAttribute('aria-controls','home-row-menu');
  gear.onclick=()=>openHomeSessionMenu(item,gear);
  if(item.demo)gear.hidden=true;

  rowEl.append(check,btn,availability,gear);
  syncHomeExportRow(rowEl,item);
  return rowEl;
 }
 function renderRaceEventBlock(ev){
  const wrap=document.createElement('div');
  wrap.className='home-race-event';
  const head=document.createElement('div');
  head.className='home-race-event-head';
  const badge=document.createElement('span');badge.className='home-race-badge';badge.textContent='CARRERA';
  const copy=document.createElement('div');copy.className='home-race-event-copy';
  const title=document.createElement('strong');title.textContent=ev.car;
  const sub=document.createElement('small');sub.textContent=ev.layout?`${ev.circuit} · ${ev.layout}`:ev.circuit;
  copy.append(title,sub);
  const seq=document.createElement('span');seq.className='home-race-seq';seq.textContent=ev.phases.map(p=>p.label).join(' → ');
  head.append(badge,copy,seq);
  const phasesList=document.createElement('div');
  phasesList.className='home-race-phases';
  for(const ph of ev.phases)phasesList.append(renderPhaseRow(ph));
  wrap.append(head,phasesList);
  return wrap;
 }
 function renderGroupCard(group,isFirst){
  if(!expandedGroups.has(group.id))expandedGroups.set(group.id,isFirst);
  const expanded=expandedGroups.get(group.id)===true;
  const card=document.createElement('article');
  card.className='home-session-group'+(expanded?' is-expanded':'')+(group.hasRaceEvent?' has-race':'');
  card.setAttribute('role','listitem');

  const header=document.createElement('button');
  header.type='button';
  header.className='home-group-header';
  header.setAttribute('aria-expanded',String(expanded));
  header.onclick=()=>{
   expandedGroups.set(group.id,!expanded);
   render(true);
  };

  const main=document.createElement('div');main.className='home-group-main';
  const top=document.createElement('div');top.className='home-group-top';
  const when=document.createElement('span');when.className='home-group-when';when.textContent=formatGroupWhen(group.startedAt);
  top.append(when);
  if(group.hasRaceEvent){
   const raceTag=document.createElement('span');raceTag.className='home-group-pill is-race';raceTag.textContent='CARRERA';
   top.append(raceTag);
  }
  const title=document.createElement('strong');title.className='home-group-title';title.textContent=group.title;
  const sub=document.createElement('small');sub.className='home-group-sub';sub.textContent=group.subtitle;
  main.append(top,title);
  if(group.subtitle)main.append(sub);

  const aside=document.createElement('div');aside.className='home-group-aside';
  const counts=document.createElement('span');counts.className='home-group-counts';
  counts.textContent=`${group.stintCount} ${group.stintCount===1?'stint':'stints'}`+(group.totalLaps>0?` · ${group.totalLaps} vtas`:'');
  const caret=document.createElement('span');caret.className='home-group-caret';caret.setAttribute('aria-hidden','true');caret.textContent='▾';
  aside.append(counts,caret);
  header.append(main,aside);

  const body=document.createElement('div');
  body.className='home-group-body';
  body.hidden=!expanded;
  if(expanded){
   for(const entry of group.entries){
    if(entry.kind==='race_event'){
     body.append(renderRaceEventBlock(entry));
    }else{
     const stintWrap=document.createElement('div');
     stintWrap.className='home-group-stint';
     stintWrap.append(row(entry.item));
     body.append(stintWrap);
    }
   }
  }
  card.append(header,body);
  return card;
 }
 function render(force=false){
  const groups=VertexHomeModel.groupLibrarySessions(items);
  setViewText('home-library-count',total===null?'…':String(groups.length));
  const empty=total===0&&!pending&&!failed;$('home-library-empty').hidden=!empty;$('home-library-scroll').hidden=empty;
  $('home-library-status').dataset.loading=String(!!pending);
  setViewText('home-library-status',failed?'No se pudo cargar la biblioteca.':pending?'Cargando sesiones…':nextOffset===null?'':'Desliza para ver más sesiones');
  $('home-library-retry').hidden=!failed;
  if(!homeActive)return;
  const expSig=groups.map(g=>`${g.id}:${expandedGroups.get(g.id)?1:0}`).join(',');
  const key=[generation,items.length,total,homeExportMode?1:0,expSig].join('|');
  if(!force&&key===renderKey)return;
  renderKey=key;
  const focused=document.activeElement?.closest('#home-library-rows')?document.activeElement.id:null;
  const container=$('home-library-rows');
  container.replaceChildren(...groups.map((group,idx)=>renderGroupCard(group,idx===0)));
  if(focused){const target=$(focused)||$('home-library-scroll');target.focus({preventScroll:true});}
 }
 async function loadMore(){
  if(pending)return pending;if(nextOffset===null)return;
  const token=generation,offset=nextOffset;failed=false;
  const simParam=simFilter==='all'?'':'&sim='+encodeURIComponent(simFilter);
  const task=api('library?offset='+offset+'&limit='+PAGE+simParam).then(page=>{
   if(token!==generation)return;
   if(Array.isArray(page.availableSims)){
    availableSims=page.availableSims;
    simCounts=page.simCounts||{};
    if((availableSims.length<2||!availableSims.includes(simFilter))&&simFilter!=='all'){
     simFilter='all';
     renderSimFilter();
     refresh();
     return;
    }
    renderSimFilter();
   }
   const ids=new Set(items.map(item=>item.id));for(const item of page.items){if(item.brand)headerBrands.set(VertexHomeModel.brandKey(item),item.brand);if(!ids.has(item.id)){items.push(item);ids.add(item.id);}}
   total=page.total;nextOffset=page.nextOffset;renderHeaderBrand();if(visiblePicker())renderPicker();
  }).catch(error=>{if(token===generation){failed=true;$('message').textContent=error.message;}}).finally(()=>{if(token===generation){pending=null;render(true);}});
  pending=task;render();return task;
 }
 async function refresh(){
  homeAllSelected=false;syncHomeExportControls();
  generation++;pending=null;nextOffset=0;total=null;items=[];cards.clear();expandedGroups.clear();renderKey='';pickerLimit=12;
  closeHomeMenus();$('home-library-scroll').scrollTop=0;return loadMore();
 }
 function schedule(){if(scheduled)return;scheduled=true;requestAnimationFrame(()=>{scheduled=false;render();const scroll=$('home-library-scroll');if(scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<160)loadMore();});}
 async function morePicker(){if(pending)return;if(pickerLimit<items.length){pickerLimit+=PAGE;renderPicker();}else if(nextOffset!==null){pickerLimit+=PAGE;await loadMore();renderPicker();}}
 return {refresh,loadMore,render,changed,removed,renderPicker,morePicker,schedule,setSimFilter,currentSimFilter};
})();
function setupHome(){
 $('lab-logo').onclick=()=>transitionView(openHome);$('lab-logo').onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();transitionView(openHome);}};
 $('home-live-entry').onclick=()=>{if(globalThis.VertexBrowser?.enabled){transitionView(()=>VertexBrowser.openLiveDemo());return;}enterHomeLive();};
 $('home-empty-import').onclick=()=>$('portable-file').click();
 $('home-import').classList.add('home-menu-trigger');
 $('home-import').onclick=()=>{const open=$('home-import').getAttribute('aria-expanded')!=='true';closeHomeMenus();if(open){setHeaderDrop('home-import-menu','home-import',true);positionHomeMenu($('home-import-menu'),$('home-import'));}};
 $('home-import-vrtx').onclick=()=>{closeHomeMenus();$('portable-file').click();};
 $('home-import-zip').onclick=()=>{closeHomeMenus();$('portable-bundle').click();};
 $('portable-bundle').onchange=async()=>{const file=$('portable-bundle').files[0];$('portable-bundle').value='';if(file)try{await importLibraryBundle(file);}catch(error){$('message').textContent=error.message;}};
 $('home-export').onclick=()=>setHomeExportMode(!homeExportMode);
 $('home-export-cancel').onclick=()=>setHomeExportMode(false);
 $('home-export-confirm').onclick=action(async()=>{if(await exportLibrarySessions([...homeExportSelection.values()]))setHomeExportMode(false);});
 $('home-select-all').onchange=async()=>{
  if(homeSelectingAll)return;
  if(!$('home-select-all').checked){homeExportSelection.clear();homeAllSelected=false;syncHomeExportControls();HomeLibrary.render(true);return;}
  homeSelectingAll=true;syncHomeExportControls();
  try{
   const selection=new Map();let offset=0;
   const simParam=HomeLibrary.currentSimFilter()==='all'?'':'&sim='+encodeURIComponent(HomeLibrary.currentSimFilter());
   do{const page=await api('library?offset='+offset+'&limit=48'+simParam);for(const item of page.items)if(!item.demo&&VertexHomeModel.availability(item).local&&item.id!==latest?.recording)selection.set(item.id,item);offset=page.nextOffset;}while(offset!==null);
   if(homeExportMode){homeExportSelection.clear();for(const [id,item] of selection)homeExportSelection.set(id,item);homeAllSelected=true;}
  }catch(error){$('message').textContent=error.message;}
  finally{homeSelectingAll=false;syncHomeExportControls();HomeLibrary.render(true);}
 };
 syncHomeExportControls();
 $('home-cloud-trigger').onclick=()=>{const open=$('home-cloud-trigger').getAttribute('aria-expanded')!=='true';closeHomeMenus();if(open){globalThis.VertexCloud?.renderMenu?.();setHeaderDrop('home-cloud-menu','home-cloud-trigger',true);positionHomeMenu($('home-cloud-menu'),$('home-cloud-trigger'));}};
 globalThis.VertexCloud?.init?.().then(()=>{VertexCloud.pollJobs?.();return HomeLibrary.refresh();}).catch(()=>{});
 globalThis.VertexCloud?.onJobUpdate?.(()=>{
  for(const row of $('home-library-rows').querySelectorAll('[data-id]')){
   const status=row.querySelector('[data-storage="cloud"]');
   if(status)applyCloudProgress(status,{id:row.dataset.id,availability:{cloud:status.classList.contains('available')}});
  }
 });
 $('home-library-scroll').addEventListener('scroll',()=>{closeHomeMenus();HomeLibrary.schedule();},{passive:true});
 new ResizeObserver(()=>HomeLibrary.schedule()).observe($('home-library-scroll'));
 $('picker-sessions').addEventListener('scroll',()=>{const box=$('picker-sessions');if(box.scrollTop+box.clientHeight>=box.scrollHeight-100)HomeLibrary.morePicker();},{passive:true});
 $('home-library-retry').onclick=()=>HomeLibrary.loadMore();
 document.addEventListener('pointerdown',event=>{if(!event.target.closest('.home-popover,.home-menu-trigger,.home-row-settings,.home-account-trigger'))closeHomeMenus();});
 document.addEventListener('keydown',event=>{if(event.key==='Escape'){const target=homeMenuTrigger&&$(homeMenuTrigger);closeHomeMenus();if(target?.isConnected)target.focus({preventScroll:true});}});
 window.addEventListener('resize',closeHomeMenus);
 $('home-delete-cancel').onclick=()=>{const id=homeDeleteTarget?.item?.id;$('home-delete-dialog').close();homeDeleteTarget=null;id&&$('home-settings-'+id)?.focus({preventScroll:true});};
 $('home-delete-confirm').onclick=async()=>{
  if(!homeDeleteTarget)return;const {item:target,scope}=homeDeleteTarget;const state=VertexHomeModel.availability(target);$('home-delete-confirm').disabled=true;$('home-delete-error').hidden=true;
  try{
   if((scope==='delete-cloud'||scope==='delete-all')&&state.cloud)await VertexCloud.deleteCloudSession(target.id,target.cloud?.driveFolderId);
   if(scope!=='delete-cloud'&&state.local)await api('delete/'+target.id,{confirm:true,removeLocal:true});
   $('home-delete-dialog').close();homeDeleteTarget=null;
   if(scope==='delete-cloud'&&state.local){await HomeLibrary.refresh();$('message').textContent='Respaldo eliminado de Google Drive. Tu copia local se conserva.';}
   else if(scope==='delete-local'&&state.cloud){await HomeLibrary.refresh();$('message').textContent='Copia local eliminada. Tu respaldo en Google Drive se conserva.';}
   else{HomeLibrary.removed(target.id);$('message').textContent=scope==='delete-cloud'?'Sesión eliminada de Google Drive.':scope==='delete-all'&&state.cloud?'Sesión eliminada de este dispositivo y de Google Drive.':'Sesión eliminada de este dispositivo.';}
  }
  catch(error){$('home-delete-error').textContent=error.message;$('home-delete-error').hidden=false;}
  finally{$('home-delete-confirm').disabled=false;}
 };
 updateHomeLive();
}

let viewTransitionTask=null;
function transitionView(change){
 if(viewTransitionTask)return viewTransitionTask;
 if(matchMedia('(prefers-reduced-motion: reduce)').matches)return Promise.resolve().then(change);
 const task=(async()=>{
  let curtain=$('view-transition');if(!curtain){curtain=document.createElement('div');curtain.id='view-transition';curtain.setAttribute('aria-hidden','true');document.body.append(curtain);}
  curtain.classList.add('is-covering');
  try{await new Promise(resolve=>setTimeout(resolve,170));await change();await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));}
  finally{curtain.classList.remove('is-covering');await new Promise(resolve=>setTimeout(resolve,280));}
 })();
 viewTransitionTask=task;task.finally(()=>{if(viewTransitionTask===task)viewTransitionTask=null;}).catch(()=>{});return task;
}
function enterHomeLive(){return transitionView(openLiveView);}

function syncHomeExportRow(card,item){
 const check=card.querySelector('.home-export-check');check.hidden=!homeExportMode||!!item.demo;check.checked=!item.demo&&homeExportSelection.has(item.id);check.disabled=!!item.demo||homeSelectingAll||!VertexHomeModel.availability(item).local||item.id===latest?.recording;
 card.classList.toggle('export-selected',homeExportMode&&check.checked);
}
function syncHomeExportControls(){
 document.body.classList.toggle('home-export-mode',homeExportMode);
 $('home-export').setAttribute('aria-pressed',String(homeExportMode));
 $('home-select-all-wrap').hidden=!homeExportMode;$('home-export-bar').hidden=!homeExportMode;
 $('home-select-all').disabled=homeSelectingAll;$('home-select-all').checked=homeSelectingAll||(homeAllSelected&&homeExportSelection.size>0);$('home-select-all').indeterminate=!homeSelectingAll&&!homeAllSelected&&homeExportSelection.size>0;
 $('home-export-confirm').disabled=homeSelectingAll||!homeExportSelection.size;
 $('home-export-cancel').disabled=homeSelectingAll;$('home-export').disabled=homeSelectingAll;
 $('home-export-count').textContent=homeSelectingAll?'Seleccionando biblioteca…':homeExportSelection.size+' seleccionadas';
}
function setHomeExportMode(enabled){if(homeSelectingAll)return;closeHomeMenus();homeExportMode=enabled;homeExportSelection.clear();homeAllSelected=false;syncHomeExportControls();HomeLibrary.render(true);}
function toggleHomeExport(item,checked=!homeExportSelection.has(item.id)){
 if(item.demo||homeSelectingAll||!VertexHomeModel.availability(item).local||item.id===latest?.recording)return;
 checked?homeExportSelection.set(item.id,item):homeExportSelection.delete(item.id);homeAllSelected=false;syncHomeExportControls();HomeLibrary.render(true);
}
