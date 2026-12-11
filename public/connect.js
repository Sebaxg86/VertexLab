'use strict';
const el=id=>document.getElementById(id);
const OBS_CHECK_KEYS=['scene','format','encoder','video'];
let state=null,step=1,furthestStep=1,busy=false,polling=false,obsVerified=false,initialized=false,quickMode=false,activeMode=null;
let obsChecks={scene:false,format:false,encoder:false,video:false};
let modalSceneFeedback='';
let showingObsBusyError=false;

async function request(name,body){
 const response=await fetch('/api/'+name,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const result=await response.json();
 if(!response.ok)throw Error(result.error||'No se pudo completar la operación');
 return result;
}
function error(message){
 showingObsBusyError=false;
 el('connection-error').hidden=!message;
 el('connection-error').textContent=message||'';
 el('connection-error').title=message||'';
}
function activeUiSim(c){
 return c?.simSource==='fh6'?'fh6':'iracing';
}
function layout(){
 if(activeMode===quickMode)return;
 activeMode=quickMode;
 document.body.classList.toggle('quick-mode',quickMode);
 el('quick-panel').hidden=!quickMode;
 if(quickMode){
  el('quick-forza-slot').append(el('forza-step'));
  el('quick-obs-slot').append(el('obs-step'));
  el('quick-storage').append(el('storage-settings'));
  el('quick-actions').append(el('capture-options'));
 }else{
  el('wizard-content').prepend(el('forza-step'),el('obs-step'));
  el('ready-storage').append(el('storage-settings'));
  el('ready-actions').append(el('capture-options'));
 }
 el('intro-eyebrow').textContent=quickMode?'CONEXIONES':'PRIMERA CONEXIÓN';
 el('intro-title').textContent=quickMode?'Prepárate para conducir.':'Prepara tu próxima sesión.';
}

function renderIracingIni(ini,locked){
 const card=el('iracing-ini-card');
 const statusEl=el('iracing-ini-status');
 const fixBtn=el('fix-iracing-ini');
 const badge=el('iracing-ini-badge');
 if(!ini||!ini.exists){
  card.dataset.tone='gray';
  statusEl.textContent='Telemetría en disco · Pendiente';
  fixBtn.hidden=true;
  badge.hidden=true;
  return;
 }
 if(ini.ready){
  card.dataset.tone='green';
  statusEl.textContent='Telemetría en disco';
  fixBtn.hidden=true;
  badge.hidden=false;
  return;
 }
 card.dataset.tone='yellow';
 statusEl.textContent='Telemetría en disco · Desactivada';
 fixBtn.hidden=false;
 fixBtn.disabled=locked;
 badge.hidden=true;
}

function setSpecBadge(id,text,tone){
 const node=el(id);
 if(!node)return;
 if(!text){node.hidden=true;node.textContent='';return;}
 node.hidden=false;
 node.dataset.tone=tone||'gray';
 node.textContent=text;
}

function renderObsChecklist(c,only,locked){
 const simSource=activeUiSim(c);
 const isFh6=simSource==='fh6';
 const chk=VertexConnectModel.obsChecklistState(obsChecks,OBS_CHECK_KEYS);
 const btn=el('open-obs-specs');
 btn.hidden=only;
 btn.disabled=locked;

 if(quickMode){
  btn.dataset.tone='neutral';
  el('obs-specs-title').textContent='Guía de escena y ajustes de OBS';
  el('obs-specs-sub').textContent='Consulta los requisitos recomendados de grabación';
  el('obs-specs-pill').hidden=true;
 }else{
  el('obs-specs-pill').hidden=false;
  el('obs-specs-pill').textContent=chk.complete?'4 / 4 ✓':`${chk.done} / ${chk.total}`;
  btn.dataset.tone=chk.complete?'green':(state.obs.connected&&obsVerified?'attention':'pending');
  el('obs-specs-title').textContent='Requisitos de OBS (escena y grabación)';
  el('obs-specs-sub').textContent=chk.complete?'Todos los pasos confirmados · ver guía':'Abre y palomea los 4 pasos para continuar';
 }

 // Update modal dynamic copy & live read-only hints (if OBS is connected)
 el('spec-scene-target').textContent=isFh6?'forzahorizon6.exe':'iRacingSim64DX11.exe';
 el('spec-scene-desc').innerHTML=isFh6
  ?'Agrega <strong>Captura de juego</strong> en modo ventana específica apuntando a Forza Horizon 6 (y audio de aplicación si deseas sonido limpio).'
  :'Agrega <strong>Captura de juego</strong> en modo ventana específica apuntando a iRacing (y audio de aplicación si deseas sonido limpio).';

 const setup=state.obs.connected?state.obs.setup:null;
 if(setup){
  const checks=Array.isArray(setup.checks)?setup.checks:[];
  const byId=Object.fromEntries(checks.map(i=>[i.id,i]));
  const sceneCheck=byId.scene;
  const fmtCheck=byId.format;
  const encCheck=byId.encoder;
  if(sceneCheck){
   const tone=sceneCheck.status==='ok'?'green':sceneCheck.status==='warn'?'yellow':'red';
   setSpecBadge('spec-badge-scene',sceneCheck.status==='ok'?`${setup.currentScene||'Escena'} ✓`:sceneCheck.label,tone);
  }
  if(fmtCheck){
   const tone=fmtCheck.status==='ok'?'green':fmtCheck.status==='warn'?'yellow':'red';
   setSpecBadge('spec-badge-format',fmtCheck.status==='ok'?`${fmtCheck.label} ✓`:fmtCheck.label,tone);
  }
  if(encCheck){
   const tone=encCheck.status==='ok'?'green':encCheck.status==='warn'?'yellow':'red';
   setSpecBadge('spec-badge-encoder',encCheck.status==='ok'?`${encCheck.label} ✓`:encCheck.label,tone);
  }
  const v=setup.video||{};
  if(v.width&&v.height&&v.fps){
   const okRes=v.height>=720&&v.fps>=30;
   setSpecBadge('spec-badge-video',`${v.height}p · ${v.fps} FPS${okRes?' ✓':''}`,okRes?'green':'yellow');
  }else{
   setSpecBadge('spec-badge-video','');
  }
 }else{
  for(const id of ['spec-badge-scene','spec-badge-format','spec-badge-encoder','spec-badge-video'])setSpecBadge(id,'');
 }

 for(const key of OBS_CHECK_KEYS){
  const input=document.querySelector(`[data-obs-check="${key}"]`);
  const row=document.querySelector(`[data-check-item="${key}"]`);
  if(input)input.checked=!!obsChecks[key];
  if(row)row.classList.toggle('checked',!!obsChecks[key]);
 }

 el('obs-modal-progress').textContent=quickMode?'GUÍA OBS':(chk.complete?'4 / 4 ✓':`${chk.done} / ${chk.total}`);
 el('obs-modal-progress').dataset.tone=quickMode?'gray':(chk.complete?'green':'yellow');

 const createBtn=el('modal-create-scene');
 createBtn.hidden=!(state.obs.connected&&!state.obs.externalRecording);
 createBtn.disabled=locked;
 createBtn.textContent=modalSceneFeedback||'Auto-configurar y centrar OBS';

 const autoCfgBtn=el('obs-autoconfig-btn');
 autoCfgBtn.hidden=only||!(state.obs.connected&&!state.obs.externalRecording);
 autoCfgBtn.disabled=locked;
 autoCfgBtn.textContent=modalSceneFeedback||'Auto-configurar y centrar OBS';

 const confirmBtn=el('confirm-obs-modal');
 if(quickMode){
  el('obs-modal-note').textContent='Puedes revisar estos ajustes en OBS en cualquier momento.';
  confirmBtn.disabled=false;
  confirmBtn.innerHTML='Cerrar <span>✓</span>';
 }else{
  const rem=chk.total-chk.done;
  el('obs-modal-note').textContent=chk.complete
   ?'Todos los requisitos confirmados. Ya puedes continuar.'
   :`Marca ${rem===1?'el paso restante':'los '+rem+' pasos restantes'} al verificarlos en OBS.`;
  confirmBtn.disabled=!chk.complete;
  confirmBtn.innerHTML=chk.complete?'Listo, confirmar <span>✓</span>':`Faltan ${rem} pasos`;
 }
}

function render(){
 if(!state?.connect)return;
 const c=state.connect;
 const simSource=activeUiSim(c);
 const effectiveState=c.simSource===simSource?state:{...state,connect:{...c,simSource}};
 const signal=VertexConnectModel.simSignal(effectiveState,quickMode);
 const connected=signal.online;
 const locked=busy||!!state.recording;
 layout();
 document.body.dataset.step=String(step);
 document.body.dataset.simSource=simSource;

 for(const btn of el('sim-mode-switch').querySelectorAll('button[data-sim]')){
  const active=btn.dataset.sim===simSource;
  btn.classList.toggle('active',active);
  btn.setAttribute('aria-pressed',String(active));
  btn.disabled=locked;
 }
 el('iracing-config').hidden=simSource==='fh6';
 el('forza-config').hidden=simSource==='iracing';
 renderIracingIni(c.iracingIni,locked);

 el('forza-signal').className='signal '+(connected?'connected':'waiting');
 el('forza-signal').dataset.tone=signal.tone;
 el('forza-state').textContent=signal.label;
 el('forza-detail').textContent=signal.detail;
 el('forza-next').disabled=locked||!connected;

 const only=el('telemetry-only').checked;
 const externalObs=!only&&!!state.obs.connected&&!!state.obs.externalRecording;
 const launchingObs=!only&&!state.obs.connected&&!!c.obsLaunching;
 const obs=VertexConnectModel.obsState(!!state.obs.connected,only,externalObs);
 el('obs-signal').dataset.tone=launchingObs?'yellow':obs.tone;
 el('obs-signal-label').textContent=launchingObs?'INICIANDO OBS':obs.text;
 for(const input of el('obs-fields').querySelectorAll('input,button'))input.disabled=locked||only;
 for(const id of ['udp-port','apply-port','telemetry-only','data-path','browse-folder','save-folder','auto-record','launch-with-windows','auto-launch-obs'])el(id).disabled=locked;
 el('auto-launch-obs').disabled=locked||only;
 el('obs-state').textContent=only?'Solo telemetría · sin video':externalObs?(state.obs.externalPaused?'OBS tiene una grabación pausada. Detenla en OBS para grabar sesiones automáticamente.':'OBS ya está grabando por tu cuenta. Detenla en OBS para grabar sesiones automáticamente.'):launchingObs?'Iniciando y configurando OBS automáticamente…':obsVerified&&state.obs.connected?'OBS conectado · listo para grabar':'OBS pendiente de conexión';

 const chk=VertexConnectModel.obsChecklistState(obsChecks,OBS_CHECK_KEYS);
 const canContinue=VertexConnectModel.canContinueObs(!!state.obs.connected,obsVerified,only,chk.complete);
 el('obs-next').disabled=locked||!canContinue;
 renderObsChecklist(c,only,locked);

 el('forza-body').hidden=!quickMode&&step!==1;
 el('obs-step').hidden=!quickMode&&(step===1||step===3);
 el('obs-body').hidden=!quickMode&&step!==2;
 el('forza-step').hidden=!quickMode&&step===3;
 el('ready-step').hidden=quickMode||step!==3;
 el('forza-step').classList.toggle('completed',!quickMode&&step>1);
 el('forza-check').hidden=quickMode||step<2;
 el('forza-heading').setAttribute('aria-expanded',String(quickMode||step===1));
 el('obs-heading').setAttribute('aria-expanded',String(quickMode||step===2));
 el('forza-heading').disabled=quickMode;
 el('obs-heading').disabled=quickMode;
 for(const item of document.querySelectorAll('.progress [data-step]')){
  item.classList.toggle('current',Number(item.dataset.step)===step);
  item.classList.toggle('done',Number(item.dataset.step)<step);
  item.setAttribute('aria-current',Number(item.dataset.step)===step?'step':'false');
  item.disabled=locked||Number(item.dataset.step)>furthestStep;
 }

 const simName=simSource==='fh6'?'Forza Horizon 6':'iRacing';
 el('ready-forza').textContent=connected?`${simName} · conectado`:`${simName} · listo`;
 const fmtLabel=state.obs.setup?.recFormat==='hybrid_mp4'?' · Hybrid MP4':'';
 el('ready-video').textContent=only?'Solo telemetría':externalObs?'OBS ocupado (detén grabación)':state.obs.connected?`Video + telemetría${fmtLabel}`:'OBS pendiente';
 el('open-app').disabled=busy||!c.complete;

 const summary=VertexConnectModel.readiness(connected,!!state.obs.connected,only,externalObs,VertexConnectModel.simLabelFor(simSource));
 el('intro-status').dataset.tone=summary.tone;
 el('intro-status').dataset.ready=String(summary.tone==='green');
 el('intro-status').textContent=summary.text;

 const obsBusyMsg=externalObs?(state.obs.externalPaused?'OBS tiene una grabación pausada. Detenla en OBS antes de iniciar una sesión para grabar video.':'OBS ya graba por tu cuenta. Detén esa grabación en OBS antes de iniciar una sesión.'):'';
 if(!busy&&!c.error){
  if(obsBusyMsg){error(obsBusyMsg);showingObsBusyError=true;}
  else if(showingObsBusyError)error('');
 }
 renderHub(c);
}

// VertexConnect Center: center Hub connection (hidden in the personal edition).
let hubNote='';
function hubTimeAgo(iso){
 const ms=Date.parse(iso||'');
 if(!Number.isFinite(ms))return '—';
 const s=Math.max(0,Math.round((Date.now()-ms)/1000));
 if(s<60)return 'Hace segundos';
 if(s<3600)return `Hace ${Math.round(s/60)} min`;
 return new Date(ms).toLocaleTimeString('es-MX',{hour:'2-digit',minute:'2-digit',hour12:true});
}
function hubStatus(h){
 if(!h||!h.tokenSaved||!h.hubUrl)return {tone:'gray',label:'SIN VINCULAR',state:'Sin vincular'};
 if(!h.enabled)return {tone:'yellow',label:'EN PAUSA',state:'Envío pausado'};
 const seen=Date.parse(h.lastHeartbeatAt||'');
 if(Number.isFinite(seen)&&Date.now()-seen<=90000)return {tone:'green',label:'EN LÍNEA',state:'Conectado'};
 if(h.lastError)return {tone:'red',label:'SIN CONEXIÓN',state:'Sin conexión'};
 return {tone:'yellow',label:'CONECTANDO',state:'Conectando…'};
}
function renderHub(c){
 const center=c.edition==='center';
 el('edition-tag').hidden=!center;
 el('hub-pill').hidden=!center;
 if(!center){el('hub-modal').hidden=true;return;}
 const h=c.hub||{};
 const st=hubStatus(h);
 const queue=Number(h.queueDepth)||0;
 el('hub-pill').dataset.tone=st.tone;
 el('hub-pill-label').textContent=`CENTRO · ${st.label}${queue?` · ${queue}`:''}`;
 el('hub-modal-pill').dataset.tone=st.tone;
 el('hub-modal-pill').textContent=st.label;
 el('hub-stat-state').textContent=st.state;
 el('hub-stat-queue').textContent=String(queue);
 el('hub-stat-sync').textContent=hubTimeAgo(h.lastSyncAt);
 el('hub-stat-pilot').textContent=h.activePilotName||'—';
 el('hub-token').placeholder=h.tokenSaved?'Token guardado · déjalo vacío para conservarlo':'Pega el token generado en el panel del centro';
 el('hub-clear-token').hidden=!h.tokenSaved;
 el('hub-modal-note').textContent=hubNote||(h.lastError&&st.tone!=='green'?`Último error: ${h.lastError}`:'Genera el token del simulador en el panel de administración del centro.');
 for(const id of ['hub-url','hub-token','hub-enabled','hub-delete-video','hub-save','hub-clear-token'])el(id).disabled=busy;
}
function openHubModal(){
 const h=state?.connect?.hub||{};
 hubNote='';
 el('hub-url').value=h.hubUrl||'';
 el('hub-token').value='';
 el('hub-enabled').checked=h.tokenSaved?!!h.enabled:true;
 el('hub-delete-video').checked=!!h.deleteLocalVideoAfterUpload;
 el('hub-modal').hidden=false;
 render();
 el(h.hubUrl?'hub-token':'hub-url').focus();
}
function closeHubModal(){el('hub-modal').hidden=true;}

function openObsModal(){
 modalSceneFeedback='';
 el('obs-modal').hidden=false;
 if(state?.obs?.connected){
  request('connect/obs-check',{}).then(()=>refresh()).catch(()=>{});
 }
 render();
}
function closeObsModal(){
 el('obs-modal').hidden=true;
}

async function refresh(){
 if(polling)return;
 polling=true;
 try{
  state=await request('status');
  if(!state.connect)throw Error('Abre VertexConnect desde su acceso directo.');
  if(!initialized){
   initialized=true;
   el('udp-port').value=state.connect.udpPort;
   el('obs-port').value=state.connect.obsPort;
   el('data-path').value=state.connect.dataPath;
   el('auto-record').checked=state.connect.auto;
   el('telemetry-only').checked=state.connect.telemetryOnly;
   el('launch-with-windows').checked=!!state.connect.launchWithWindows;
   el('auto-launch-obs').checked=!!state.connect.autoLaunchObs;
   obsVerified=state.obs.connected;
   quickMode=state.connect.complete;
   if(quickMode)obsChecks={scene:true,format:true,encoder:true,video:true};
   step=quickMode?3:1;
  }else if(!quickMode&&state.connect.complete){
   quickMode=true;
   obsVerified=!!state.obs.connected;
   obsChecks={scene:true,format:true,encoder:true,video:true};
   step=3;
   el('auto-record').checked=!!state.connect.auto;
   el('telemetry-only').checked=!!state.connect.telemetryOnly;
   if(!state.connect.error)error('');
  }
  if(state.obs.connected&&state.connect.edition==='center')obsVerified=true;
  if(state.connect.error&&!busy)error(state.connect.error);
  render();
 }catch(e){error(e.message);}finally{polling=false;}
}

function action(handler){
 return async()=>{
  if(busy)return;
  busy=true;
  error('');
  render();
  try{await handler();await refresh();}
  catch(e){error(e.message);}
  finally{busy=false;render();}
 };
}

for(const btn of el('sim-mode-switch').querySelectorAll('button[data-sim]')){
 btn.onclick=action(async()=>{
  await request('connect/sim',{simSource:btn.dataset.sim});
 });
}
el('fix-iracing-ini').onclick=action(async()=>{
 await request('connect/iracing-ini',{});
});
el('apply-port').onclick=action(async()=>{
 await request('connect/udp',{port:el('udp-port').value});
});
el('forza-next').onclick=action(async()=>{
 await request('connect/sim',{confirm:true});
 step=2;
 furthestStep=Math.max(furthestStep,2);
});
el('forza-heading').onclick=()=>{if(!quickMode&&!busy){step=1;render();}};
el('obs-heading').onclick=()=>{if(!quickMode&&!busy&&furthestStep>=2){step=2;render();}};
for(const button of document.querySelectorAll('.progress [data-step]')){
 button.onclick=()=>{const target=Number(button.dataset.step);if(!quickMode&&!busy&&target<=furthestStep){step=target;render();}};
}
el('test-obs').onclick=action(async()=>{
 obsVerified=false;
 await request('connect/obs',{port:el('obs-port').value,password:el('obs-password').value});
 el('obs-password').value='';
 obsVerified=true;
 if(quickMode)await request('connect/complete',{telemetryOnly:false,auto:el('auto-record').checked});
});
el('open-obs-specs').onclick=openObsModal;
el('close-obs-modal').onclick=closeObsModal;
el('confirm-obs-modal').onclick=closeObsModal;
el('obs-modal').onclick=event=>{if(event.target===el('obs-modal'))closeObsModal();};
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!el('obs-modal').hidden)closeObsModal();});
el('hub-pill').onclick=openHubModal;
el('close-hub-modal').onclick=closeHubModal;
el('hub-modal').onclick=event=>{if(event.target===el('hub-modal'))closeHubModal();};
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!el('hub-modal').hidden&&!busy)closeHubModal();});
el('hub-save').onclick=action(async()=>{
 hubNote='Guardando y probando conexión…';
 const token=el('hub-token').value.trim();
 const res=await request('connect/hub',{
  hubUrl:el('hub-url').value.trim(),
  token,
  enabled:el('hub-enabled').checked,
  deleteLocalVideoAfterUpload:el('hub-delete-video').checked,
 });
 el('hub-token').value='';
 hubNote=res.online?'Conectado con el centro ✓':'Guardado. El envío está en pausa o falta el token.';
});
el('hub-clear-token').onclick=action(async()=>{
 await request('connect/hub',{clearToken:true,enabled:false});
 el('hub-enabled').checked=false;
 hubNote='Token eliminado de esta PC.';
});
for(const input of document.querySelectorAll('[data-obs-check]')){
 input.onchange=()=>{
  obsChecks[input.dataset.obsCheck]=input.checked;
  render();
 };
}
async function runObsAutoConfig(){
 const simSource=activeUiSim(state?.connect);
 const res=await request('connect/obs-autoconfig',{sim:simSource});
 const createdName=res?.sceneName||'VertexLab';
 obsChecks={scene:true,format:true,encoder:true,video:true};
 modalSceneFeedback=`"${createdName}" centrada y lista ✓`;
}
el('modal-create-scene').onclick=action(runObsAutoConfig);
el('obs-autoconfig-btn').onclick=action(runObsAutoConfig);
for(const id of ['obs-port','obs-password'])el(id).oninput=()=>{obsVerified=false;render();};
el('telemetry-only').onchange=action(async()=>{
 if(quickMode){
  try{await request('connect/video',{telemetryOnly:el('telemetry-only').checked});}
  catch(e){el('telemetry-only').checked=state.connect.telemetryOnly;throw e;}
 }
});
el('obs-next').onclick=action(async()=>{
 await request('connect/complete',{telemetryOnly:el('telemetry-only').checked,auto:el('auto-record').checked});
 step=3;
 furthestStep=3;
});

let folderSavedTimer=null;
function flashFolderSaved(){
 clearTimeout(folderSavedTimer);
 el('save-folder').textContent='Guardado ✓';
 folderSavedTimer=setTimeout(()=>{el('save-folder').textContent='Guardar';},1600);
}
async function saveSessionsFolder(path){
 const clean=String(path||'').trim();
 if(!clean)return;
 await request('connect/data',{path:clean});
 flashFolderSaved();
}
el('save-folder').onclick=action(async()=>{await saveSessionsFolder(el('data-path').value);});
el('auto-record').onchange=action(async()=>{if(state.connect.complete)await request('auto',{enabled:el('auto-record').checked});});
el('launch-with-windows').onchange=action(async()=>{await request('connect/startup',{launchWithWindows:el('launch-with-windows').checked});});
el('auto-launch-obs').onchange=action(async()=>{await request('connect/startup',{autoLaunchObs:el('auto-launch-obs').checked});});
el('open-app').onclick=action(async()=>{
 const typed=el('data-path').value.trim();
 if(typed&&state?.connect&&typed!==state.connect.dataPath&&!state.recording){await saveSessionsFolder(typed);}
 quickMode=true;
 render();
 if(window.pywebview?.api){await window.pywebview.api.open_vertexlab();}else location.assign('/');
});
for(const button of document.querySelectorAll('[data-copy]')){
 button.onclick=action(async()=>{
  await navigator.clipboard.writeText(button.dataset.copy);
  button.dataset.copied='true';
  setTimeout(()=>delete button.dataset.copied,1200);
 });
}
function enableNativeControls(){
 el('browse-folder').hidden=false;
 for(const id of ['window-minimize','window-close'])el(id).disabled=false;
}
window.addEventListener('pywebviewready',enableNativeControls);
el('window-minimize').onclick=()=>window.pywebview?.api.minimize_window();
el('window-close').onclick=()=>window.pywebview?.api.close_window();
for(const id of ['window-minimize','window-close'])el(id).disabled=true;
el('browse-folder').onclick=action(async()=>{
 const path=await window.pywebview.api.choose_folder();
 if(path){el('data-path').value=path;await saveSessionsFolder(path);}
});
window.addEventListener('vertexconnectshown',async()=>{
 await refresh();
 if(quickMode&&state?.connect.complete){
  el('udp-port').value=state.connect.udpPort;
  el('obs-port').value=state.connect.obsPort;
  el('data-path').value=state.connect.dataPath;
  el('auto-record').checked=state.connect.auto;
  el('telemetry-only').checked=state.connect.telemetryOnly;
  el('launch-with-windows').checked=!!state.connect.launchWithWindows;
  el('auto-launch-obs').checked=!!state.connect.autoLaunchObs;
  obsVerified=state.obs.connected;
  render();
 }
});
// Keep the common controls inside the hidden final step until status arrives.
el('ready-storage').append(el('storage-settings'));
el('ready-actions').append(el('capture-options'));
refresh();
setInterval(refresh,800);
