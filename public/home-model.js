/* Small, shared library rules. No telemetry/video is loaded to browse sessions. */
(function(root){
 function sessionSim(item){
  return item?.sim==='iracing'?'iracing':'fh6';
 }
 function simDisplayName(sim){
  if(sim==='iracing')return 'iRacing';
  if(sim==='fh6')return 'Forza Horizon 6';
  return sim||'Simulador';
 }
 function librarySims(items){
  const simCounts={};
  for(const item of items||[]){
   const key=sessionSim(item);
   simCounts[key]=(simCounts[key]||0)+1;
  }
  const availableSims=['iracing','fh6'].filter(key=>(simCounts[key]||0)>0);
  return {simCounts,availableSims};
 }
 function page(items,offset=0,limit=12,sim=null){
  const ordered=[...items].sort((a,b)=>(b.created||0)-(a.created||0)||String(a.id).localeCompare(String(b.id)));
  const {simCounts,availableSims}=librarySims(ordered);
  const activeSim=sim==='iracing'||sim==='fh6'?sim:null;
  const filtered=activeSim?ordered.filter(item=>sessionSim(item)===activeSim):ordered;
  offset=Math.max(0,Math.trunc(Number(offset)||0));limit=Math.max(1,Math.min(48,Math.trunc(Number(limit)||12)));
  const end=Math.min(filtered.length,offset+limit);
  return {items:filtered.slice(offset,end),total:filtered.length,nextOffset:end<filtered.length?end:null,simCounts,availableSims};
 }
 function windowRange(count,scroll,height,rowHeight=112,overscan=3){
  const start=Math.max(0,Math.min(count,Math.floor(Math.max(0,scroll)/rowHeight)-overscan));
  const end=Math.min(count,Math.max(start,Math.ceil((Math.max(0,scroll)+Math.max(0,height))/rowHeight)+overscan));
  return {start,end,top:start*rowHeight,bottom:(count-end)*rowHeight};
 }
 function availability(item){return {local:item.availability?.local!==false,cloud:item.availability?.cloud===true,temporary:item.availability?.temporary===true};}
 function actions(item,activeId,cloudState){
  const state=availability(item),active=item.id===activeId,connected=!!cloudState?.connected;
  return [
   {key:'favorite',label:item.featured?'Quitar favorito':'Marcar favorito',enabled:true},
   ...(state.local&&!state.cloud?[{key:'sync',label:'Sincronizar con Google Drive',enabled:connected&&!active,soon:!connected}]:[]),
   ...(!state.local&&state.cloud?[{key:'download',label:'Descargar a este dispositivo',enabled:connected,soon:!connected}]:[]),
   ...(state.local?[{key:'delete-local',label:'Eliminar de este dispositivo…',enabled:!active,danger:true}]:[]),
   ...(state.cloud?[{key:'delete-cloud',label:'Eliminar de Google Drive…',enabled:connected&&!active,soon:!connected,danger:true}]:[]),
   {key:'delete-all',label:'Eliminar definitivamente…',enabled:!active&&(!state.cloud||connected),danger:true}
  ];
 }
 function snapTop(top,max,rowHeight=112){max=Math.max(0,max);top=Math.max(0,Math.min(max,top));if(max-top<=1)return max;return Math.max(0,Math.min(Math.floor(max/rowHeight),Math.round(top/rowHeight)))*rowHeight;}

 function classLabel(id,pi){
  // FH6 Data Out: D=0 through X=7. Some senders still report X as 6 / 999.
  if(id===6&&pi===999)return 'X';
  return Number.isInteger(id)?['D','C','B','A','S1','S2','R','X'][id]||null:null;
 }
 const SESSION_TYPE_LABELS={
  'offline testing':'Test','testing':'Test','test':'Test',
  'practice':'Practice','open practice':'Practice','lone practice':'Practice',
  'qualify':'Qualify','open qualify':'Qualify','lone qualify':'Qualify',
  'warmup':'Warmup','warm up':'Warmup',
  'race':'Race','feature':'Feature','heat':'Heat',
  'time trial':'Time Trial','time attack':'Time Attack'
 };
 function sessionTypeLabel(type){
  if(typeof type!=='string')return null;
  const trimmed=type.trim();
  if(!trimmed)return null;
  return SESSION_TYPE_LABELS[trimmed.toLowerCase()]||trimmed;
 }
 function trackDisplay(trackName,trackConfig){
  const track=typeof trackName==='string'?trackName.trim():'';
  const rawConfig=typeof trackConfig==='string'?trackConfig.trim():'';
  if(!track&&!rawConfig)return {track:'',config:'',full:''};
  const duplicate=track&&rawConfig&&track.toLowerCase().includes(rawConfig.toLowerCase());
  const config=duplicate?'':rawConfig;
  return {track,config,full:track&&config?`${track} · ${config}`:track||config};
 }
 function isAutoSessionName(item){
  const name=typeof item?.name==='string'?item.name.trim():'';
  if(!name)return true;
  const car=typeof item?.carName==='string'?item.carName.trim():'';
  if(car&&name===car)return true;
  const track=typeof item?.trackName==='string'?item.trackName.trim():'';
  const sessionType=typeof item?.sessionType==='string'?item.sessionType.trim():'';
  const candidates=[
   [sessionType,track,car].filter(Boolean).join(' · '),
   [track,car].filter(Boolean).join(' · '),
   [car,track].filter(Boolean).join(' · ')
  ].filter(Boolean);
  return candidates.includes(name);
 }
 function sessionPresentation(item){
  const sim=item?.sim||'fh6';
  const isIracing=sim==='iracing';
  const car=typeof item?.carName==='string'&&item.carName.trim()&&!item.carName.startsWith('Vehículo #')?item.carName.trim():'';
  const rawName=typeof item?.name==='string'?item.name.trim():'';
  const auto=isAutoSessionName(item);
  const customName=!auto&&rawName?rawName:null;
  const circuit=trackDisplay(item?.trackName,item?.trackConfig);
  const sessionLabel=sessionTypeLabel(item?.sessionType);
  const simLabel=isIracing?'iRacing':null;
  const hasRichTrack=!!circuit.full;
  if(isIracing||hasRichTrack){
   return {
    structured:true,
    sim,
    simLabel,
    sessionLabel,
    eyebrow:simLabel?`ANÁLISIS · ${simLabel.toUpperCase()}`:'ANÁLISIS DE SESIÓN',
    headerTitle:customName||car||circuit.track||rawName||'Sesión',
    headerCarNote:customName&&car?car:null,
    listTitle:car||rawName||circuit.track||'Sesión',
    listSubtitle:customName&&circuit.full?`${customName} · ${circuit.full}`:customName||circuit.full||null,
    track:circuit.track||null,
    trackConfig:circuit.config||null,
    trackFull:circuit.full||null
   };
  }
  return {
   structured:false,
   sim,
   simLabel:null,
   sessionLabel:null,
   eyebrow:'ANÁLISIS DE SESIÓN',
   headerTitle:rawName||car||'Sesión',
   headerCarNote:null,
   listTitle:car||rawName||'Sesión',
   listSubtitle:car&&rawName&&rawName!==car?rawName:null,
   track:null,
   trackConfig:null,
   trackFull:null
  };
 }
 function brandKey(item){
  const ordinal=Number(item?.carOrdinal);
  if(Number.isFinite(ordinal)&&ordinal>0)return 'ord:'+ordinal;
  const name=typeof item?.carName==='string'?item.carName.trim().toLowerCase():'';
  if(name)return 'car:'+name;
  return item?.id?'id:'+item.id:'ord:0';
 }
 const brandMatchersCache=new WeakMap();
 function resolveBrandByName(carName,brandsMap){
  if(typeof carName!=='string'||!carName.trim()||!brandsMap||typeof brandsMap!=='object')return null;
  let matchers=brandMatchersCache.get(brandsMap);
  if(!matchers){
   const byName=new Map();
   for(const entry of Object.values(brandsMap)){
    if(entry&&typeof entry==='object'&&entry.name&&entry.logo){
     const k=entry.name.toLowerCase();
     if(!byName.has(k))byName.set(k,entry);
    }
   }
   const escapeReg=s=>s.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
   const boundary=p=>new RegExp('(?:^|[^a-z0-9])(?:'+p+')(?=$|[^a-z0-9])','i');
   const aliases=[
    ['bmw\\s+m(?:\\d|\\s|-|$)','bmw m'],
    ['mercedes[- ]?amg|amg','mercedes-amg'],
    ['mercedes','mercedes-benz'],
    ['corvette','chevrolet corvette'],
    ['mustang','ford mustang'],
    ['chevy','chevrolet'],
    ['vw','volkswagen'],
    ['gr86|supra','toyota'],
    ['mx-?5|miata','mazda'],
    ['citroen','citroën']
   ];
   matchers=[];
   for(const [pat,target] of aliases)if(byName.has(target))matchers.push([boundary(pat),byName.get(target)]);
   for(const key of [...byName.keys()].sort((a,b)=>b.length-a.length))matchers.push([boundary(escapeReg(key)),byName.get(key)]);
   brandMatchersCache.set(brandsMap,matchers);
  }
  for(const [re,entry] of matchers)if(re.test(carName))return entry;
  return null;
 }
 const PHASE_LABELS={practice:'Práctica',qualify:'Qualy',race:'Carrera',test:'Test'};
 function sessionPhase(type){
  const clean=typeof type==='string'?type.trim().toLowerCase():'';
  if(!clean)return 'test';
  if(/race|feature|heat|sprint/.test(clean))return 'race';
  if(/qualif|qualy/.test(clean))return 'qualify';
  if(/^(?:open |lone )?practice$|^warm\s?up$/.test(clean))return 'practice';
  return 'test';
 }
 function normTokenText(v){
  if(typeof v!=='string')return '';
  return v.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/[^a-z0-9]+/g,' ').trim().split(/\s+/).filter(Boolean).sort().join(' ');
 }
 function normLayoutToken(track,layout){
  const t=normTokenText(track),l=normTokenText(layout);
  if(t.includes('spa')&&t.includes('francorchamps')&&(l==='grand pits prix'||l==='grand prix'))return 'grand prix';
  return l;
 }
 function sameCombo(a,b){
  if(a?.trackId!=null&&b?.trackId!=null&&Number(a.trackId)!==Number(b.trackId))return false;
  if(a?.carId!=null&&b?.carId!=null&&Number(a.carId)!==Number(b.carId))return false;
  const ta=normTokenText(a?.trackName),tb=normTokenText(b?.trackName);
  const ca=normTokenText(a?.carName),cb=normTokenText(b?.carName);
  if(!ta||!tb||ta!==tb||!ca||!cb||ca!==cb)return false;
  const la=normLayoutToken(a?.trackName,a?.trackConfig),lb=normLayoutToken(b?.trackName,b?.trackConfig);
  return !la||!lb||la===lb;
 }
 function itemCreatedSec(item){return Number(item?.created)||0;}
 function itemEndedSec(item){
  const ended=Number(item?.ended);
  if(Number.isFinite(ended)&&ended>0)return ended;
  return itemCreatedSec(item)+(Number(item?.duration)||0);
 }
 function phaseOrder(phase){return phase==='practice'?0:phase==='qualify'?1:phase==='race'?2:3;}
 function groupRaceEvents(stints){
  const chronological=[...(stints||[])].sort((a,b)=>(itemCreatedSec(a)-itemCreatedSec(b))||(Number(a.stintNumber||0)-Number(b.stintNumber||0))||String(a.id).localeCompare(String(b.id)));
  const keyOf=item=>item?.iracingSubSessionId?`sub:${item.iracingSubSessionId}`:item?.iracingSessionId?`sess:${item.iracingSessionId}`:null;
  const subBuckets=new Map();
  for(const item of chronological){
   const key=keyOf(item);
   if(!key)continue;
   const list=subBuckets.get(key)||[];
   list.push(item);
   subBuckets.set(key,list);
  }
  const raceKeys=new Set();
  for(const [key,list] of subBuckets){
   if(list.some(item=>{const p=sessionPhase(item.sessionType);return p==='race'||p==='qualify';}))raceKeys.add(key);
  }
  const attachedPractice=new Set();
  const eventMembers=new Map();
  for(const key of raceKeys)eventMembers.set(key,[...(subBuckets.get(key)||[])]);
  for(let idx=0;idx<chronological.length;idx++){
   const item=chronological[idx];
   const key=keyOf(item);
   if(key&&raceKeys.has(key))continue;
   if(sessionPhase(item.sessionType)!=='practice')continue;
   const practiceEnd=itemEndedSec(item);
   const nextRace=chronological.slice(idx+1).find(cand=>{
    const cKey=keyOf(cand);
    if(!cKey||!raceKeys.has(cKey))return false;
    const members=eventMembers.get(cKey)||[cand];
    const evStart=Math.min(...members.map(itemCreatedSec));
    const gap=evStart-practiceEnd;
    return gap>=-60&&gap<=15*60&&sameCombo(item,cand);
   });
   if(nextRace){
    const targetKey=keyOf(nextRace);
    eventMembers.get(targetKey).push(item);
    attachedPractice.add(item.id);
   }
  }
  const entries=[],emitted=new Set();
  for(const item of chronological){
   if(attachedPractice.has(item.id))continue;
   const key=keyOf(item);
   if(key&&raceKeys.has(key)){
    if(emitted.has(key))continue;
    emitted.add(key);
    const ordered=[...(eventMembers.get(key)||[])].sort((a,b)=>(phaseOrder(sessionPhase(a.sessionType))-phaseOrder(sessionPhase(b.sessionType)))||(itemCreatedSec(a)-itemCreatedSec(b)));
    const first=ordered[0];
    const phases=ordered.map(st=>{
     const phase=sessionPhase(st.sessionType);
     return {item:st,phase,label:PHASE_LABELS[phase]||sessionTypeLabel(st.sessionType)||'Stint'};
    });
    const totalDuration=ordered.reduce((sum,st)=>sum+(Number(st.duration)||0),0);
    const totalLaps=ordered.reduce((sum,st)=>sum+(Number(st.lapCount)||0),0);
    entries.push({
     kind:'race_event',
     id:key,
     car:first.carName||'Auto',
     circuit:first.trackName||'Circuito',
     layout:first.trackConfig||'',
     brand:ordered.find(st=>st.brand)?.brand||null,
     startedAt:Math.min(...ordered.map(itemCreatedSec)),
     totalDuration,
     totalLaps,
     phases
    });
   }else{
    entries.push({kind:'stint',item,startedAt:itemCreatedSec(item)});
   }
  }
  return entries;
 }
 function localDayKey(sec){
  const d=new Date((sec||0)*1000);
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
 }
 function groupLibrarySessions(items){
  const chronological=[...(items||[])].sort((a,b)=>(itemCreatedSec(a)-itemCreatedSec(b))||(Number(a.stintNumber||0)-Number(b.stintNumber||0))||String(a.id).localeCompare(String(b.id)));
  const buckets=[];
  const byKey=new Map();
  let lastUnlinked=null;
  for(const item of chronological){
   const created=itemCreatedSec(item);
   if(item.reservationId){
    const rKey=`res:${item.reservationId}`;
    let b=byKey.get(rKey);
    if(!b){
     b={id:rKey,reservationId:item.reservationId,simulatorName:item.simulatorName||null,visitStartsAt:item.visitStartsAt||null,visitDurationMinutes:item.visitDurationMinutes||null,visitService:item.visitService||null,items:[],lastEnd:0,dayKey:''};
     byKey.set(rKey,b);buckets.push(b);
    }
    b.items.push(item);
    continue;
   }
   const subKey=item.iracingSubSessionId?`sub:${item.iracingSubSessionId}`:null;
   if(subKey&&byKey.has(subKey)){
    const b=byKey.get(subKey);
    b.items.push(item);
    b.lastEnd=Math.max(b.lastEnd,itemEndedSec(item));
    lastUnlinked=b;
    continue;
   }
   const dayKey=localDayKey(created);
   if(lastUnlinked&&lastUnlinked.dayKey===dayKey&&(created-lastUnlinked.lastEnd)<=45*60){
    lastUnlinked.items.push(item);
    lastUnlinked.lastEnd=Math.max(lastUnlinked.lastEnd,itemEndedSec(item));
    if(subKey&&!byKey.has(subKey))byKey.set(subKey,lastUnlinked);
   }else{
    const b={id:`grp:${item.id}`,reservationId:null,simulatorName:item.simulatorName||null,visitStartsAt:null,visitDurationMinutes:null,visitService:null,items:[item],lastEnd:itemEndedSec(item),dayKey};
    buckets.push(b);
    lastUnlinked=b;
    if(subKey)byKey.set(subKey,b);
   }
  }
  return buckets.map(b=>{
   const entries=groupRaceEvents(b.items);
   const minItemStart=Math.min(...b.items.map(itemCreatedSec));
   const parsedVisitStart=b.visitStartsAt?Math.floor(Date.parse(b.visitStartsAt)/1000):NaN;
   const startedAt=Number.isFinite(parsedVisitStart)?parsedVisitStart:minItemStart;
   const totalLaps=b.items.reduce((sum,it)=>sum+(Number(it.lapCount)||0),0);
   const totalDuration=b.items.reduce((sum,it)=>sum+(Number(it.duration)||0),0);
   const hasRaceEvent=entries.some(e=>e.kind==='race_event');
   const hasVideo=b.items.some(it=>Boolean(it.videoPath||it.videoUrl));
   const uniqueTracks=[...new Set(b.items.map(it=>it.trackName).filter(Boolean))];
   const uniqueCars=[...new Set(b.items.map(it=>it.carName).filter(Boolean))];
   const primaryItem=b.items[0];
   let title='';
   if(b.simulatorName&&b.visitDurationMinutes){
    title=`${b.simulatorName} · ${b.visitDurationMinutes} min`;
   }else if(hasRaceEvent&&entries.length===1){
    title=`Carrera · ${entries[0].circuit}`;
   }else if(uniqueTracks.length===1&&uniqueCars.length===1){
    title=`${uniqueCars[0]} · ${uniqueTracks[0]}`;
   }else{
    title=uniqueTracks[0]||sessionPresentation(primaryItem).headerTitle;
   }
   const subtitleParts=[];
   if(uniqueTracks.length)subtitleParts.push(uniqueTracks.join(' · '));
   if(uniqueCars.length)subtitleParts.push(uniqueCars.join(' · '));
   return {
    id:b.id,
    reservationId:b.reservationId,
    simulatorName:b.simulatorName,
    visitDurationMinutes:b.visitDurationMinutes,
    visitService:b.visitService,
    startedAt,
    minItemStart,
    totalLaps,
    totalDuration,
    stintCount:b.items.length,
    hasRaceEvent,
    hasVideo,
    title,
    subtitle:subtitleParts.join(' — '),
    brand:b.items.find(it=>it.brand)?.brand||null,
    entries,
    items:b.items
   };
  }).sort((a,b)=>(b.startedAt-a.startedAt)||String(b.id).localeCompare(String(a.id)));
 }

 const api={page,windowRange,availability,actions,snapTop,classLabel,sessionSim,simDisplayName,librarySims,sessionTypeLabel,trackDisplay,sessionPresentation,brandKey,resolveBrandByName,sessionPhase,groupRaceEvents,groupLibrarySessions};root.VertexHomeModel=api;if(typeof module!=='undefined')module.exports=api;
})(globalThis);
