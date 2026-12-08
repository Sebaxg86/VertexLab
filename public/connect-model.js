/* Read-only presentation states; capture authorization remains on the service. */
(function(root){
 function simLabelFor(simSource){
  if(simSource==='fh6')return 'Forza';
  if(simSource==='iracing')return 'iRacing';
  return 'tu simulador';
 }
 function readiness(forza,obs,only,externalRecording=false,simLabel='Forza'){
  if(!only&&obs&&externalRecording)return {tone:'yellow',text:'OBS ocupado · detén tu grabación'};
  if(forza&&(obs||only))return {tone:'green',text:only?'LISTO PARA CAPTURAR · SIN VIDEO':'LISTO PARA CAPTURAR'};
  if(!forza&&(obs||only))return {tone:'yellow',text:'Esperando a '+simLabel};
  if(forza)return {tone:'yellow',text:'Esperando a OBS'};
  return {tone:'gray',text:'Desconectado'};
 }
 function obsState(connected,only,externalRecording=false){
  if(only)return {tone:'yellow',text:'Solo telemetría'};
  if(connected&&externalRecording)return {tone:'yellow',text:'OBS grabando por tu cuenta'};
  return connected?{tone:'green',text:'OBS conectado'}:{tone:'gray',text:'OBS desconectado'};
 }
 function forzaOnline(state,quick){
  if(!quick)return !!state?.connect?.forzaConnected;
  const activeSim=state?.activeSim;
  if(activeSim&&activeSim!=='fh6')return false;
  return !!(state?.packet&&!state.udpError&&(state.gameRunning===true||(Number.isFinite(state.packetAge)&&state.packetAge<5)));
 }
 function iracingOnline(state){
  return !!(state?.connect?.iracingConnected||state?.iracingConnected);
 }
 function simOnline(state,quick){
  const mode=state?.connect?.simSource||'auto';
  const ir=iracingOnline(state);
  const fh=forzaOnline(state,quick);
  if(mode==='iracing')return ir;
  if(mode==='fh6')return fh;
  return ir||fh;
 }
 function simSignal(state,quick){
  const c=state?.connect||{};
  const mode=c.simSource||'auto';
  const ir=iracingOnline(state);
  const fh=forzaOnline(state,quick);
  if(mode==='iracing'){
   if(ir)return {online:true,tone:'green',label:'iRacing conectado',detail:'Memoria compartida activa'};
   return {online:false,tone:'gray',label:'Esperando a iRacing',detail:'Entra a una sesión en iRacing. Conecta automáticamente.'};
  }
  if(mode==='fh6'){
   if(fh)return {online:true,tone:'green',label:'Forza conectado',detail:'Telemetría recibida · UDP '+(c.udpPort||5301)};
   return {online:false,tone:'gray',label:'Forza desconectado',detail:state?.udpError||'Activa Data Out y entra al juego.'};
  }
  if(ir&&fh)return {online:true,tone:'green',label:'iRacing y Forza conectados',detail:'Telemetría lista para capturar'};
  if(ir)return {online:true,tone:'green',label:'iRacing conectado',detail:'Memoria compartida activa · Forza en escucha'};
  if(fh)return {online:true,tone:'green',label:'Forza conectado',detail:'UDP '+(c.udpPort||5301)+' activo · iRacing en escucha'};
  return {online:false,tone:'gray',label:'Esperando a tu simulador',detail:state?.udpError||'Abre iRacing o conduce unos metros en Forza.'};
 }
 function obsSetupSummary(setup,simSource,boundScenes){
  if(!setup)return null;
  const checks=Array.isArray(setup.checks)?setup.checks:[];
  const byId=Object.fromEntries(checks.map(item=>[item.id,item]));
  const fmt=byId.format||{status:'ok',label:'Hybrid MP4',detail:''};
  const enc=byId.encoder||{status:'ok',label:'H.264',detail:''};
  const sceneCheck=byId.scene||{status:'ok',label:'',detail:''};
  const scenes=Array.isArray(setup.scenes)?setup.scenes:[];
  const byName=Object.fromEntries(scenes.map(s=>[s.name,s]));
  const targets=simSource==='iracing'?['iracing']:simSource==='fh6'?['fh6']:['iracing','fh6'];
  const bound=boundScenes||{};

  const outStatuses=[fmt.status,enc.status];
  const outputTone=outStatuses.includes('error')?'red':outStatuses.includes('warn')?'yellow':'green';
  let outputLabel='';
  let outputDetail='';
  if(outputTone==='green'){
   const v=setup.video||{};
   const res=(v.height&&v.fps)?` · ${v.height}p${v.fps}`:'';
   outputLabel=`${fmt.label} · ${enc.label}${res}`;
   outputDetail='Formato, codificador y pausas compatibles.';
  }else if(fmt.status==='error'||enc.status==='error'){
   const primary=fmt.status==='error'?fmt:enc;
   outputLabel=primary.label;
   outputDetail=primary.detail;
  }else{
   const primary=fmt.status==='warn'?fmt:enc;
   outputLabel=primary.label;
   outputDetail=primary.detail;
  }

  let sceneTone='green';
  let sceneBadge='✓ Captura lista';
  const missingSims=[];
  for(const simId of targets){
   const chosen=bound[simId]||'';
   const chosenInfo=chosen?byName[chosen]:null;
   const suggested=setup.suggestedScenes?.[simId]||null;
   if(chosen){
    if(!chosenInfo||!chosenInfo.hasCapture){
     sceneTone='red';
     missingSims.push(simId);
    }
   }else if(!suggested){
    missingSims.push(simId);
   }
  }
  const hasAnyBound=targets.some(simId=>Boolean(bound[simId]));
  if(sceneTone==='red'){
   sceneBadge='Escena sin captura';
  }else if(hasAnyBound){
   sceneTone='green';
   sceneBadge='✓ Escena vinculada';
  }else if(sceneCheck.status==='error'){
   sceneTone='red';
   sceneBadge='Sin captura activa';
  }else if(sceneCheck.status==='warn'){
   sceneTone='yellow';
   sceneBadge='Captura oculta';
  }else{
   sceneTone='green';
   sceneBadge='✓ Captura activa';
  }

  return {
   outputTone,
   outputLabel,
   outputDetail,
   canQuickFixOutput:!!setup.canQuickFixOutput,
   sceneTone,
   sceneBadge,
   sceneDetail:sceneCheck.detail||'',
   missingSims,
   targets,
  };
 }
 function obsChecklistState(checkedMap,keys){
  const list=Array.isArray(keys)?keys:['scene','format','encoder','video'];
  const map=checkedMap||{};
  let done=0;
  for(const k of list)if(map[k])done++;
  return {done,total:list.length,complete:done===list.length};
 }
 function canContinueObs(obsConnected,obsVerified,only,checklistComplete){
  if(only)return true;
  return !!(obsConnected&&obsVerified&&checklistComplete);
 }
 const api={readiness,obsState,forzaOnline,iracingOnline,simOnline,simLabelFor,simSignal,obsSetupSummary,obsChecklistState,canContinueObs};
 root.VertexConnectModel=api;
 if(typeof module!=='undefined')module.exports=api;
})(globalThis);
