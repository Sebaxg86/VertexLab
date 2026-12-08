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
  'offline testing':'Prueba libre','testing':'Prueba libre','test':'Prueba libre',
  'practice':'Práctica','open practice':'Práctica','lone practice':'Práctica',
  'qualify':'Clasificación','open qualify':'Clasificación','lone qualify':'Clasificación',
  'warmup':'Warm-up','warm up':'Warm-up',
  'race':'Carrera','feature':'Carrera','heat':'Carrera',
  'time trial':'Contrarreloj','time attack':'Contrarreloj'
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
 const api={page,windowRange,availability,actions,snapTop,classLabel,sessionSim,simDisplayName,librarySims,sessionTypeLabel,trackDisplay,sessionPresentation,brandKey,resolveBrandByName};root.VertexHomeModel=api;if(typeof module!=='undefined')module.exports=api;
})(globalThis);
