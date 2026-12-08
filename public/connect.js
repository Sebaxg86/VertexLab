'use strict';
const el=id=>document.getElementById(id);
let state=null,step=1,furthestStep=1,busy=false,polling=false,obsVerified=false,initialized=false,quickMode=false,activeMode=null;
let lastSceneSig='';

async function request(name,body){
 const response=await fetch('/api/'+name,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const result=await response.json();
 if(!response.ok)throw Error(result.error||'No se pudo completar la operación');
 return result;
}
function error(message){
 el('connection-error').hidden=!message;
 el('connection-error').textContent=message||'';
 el('connection-error').title=message||'';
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

function populateSceneSelect(selectEl,scenes,boundValue,suggestedName){
 const currentVal=boundValue||'';
 const opts=[{value:'',label:'Escena actual de OBS'}];
 const seen=new Set(['']);
 for(const s of scenes){
  if(!s?.name||seen.has(s.name))continue;
  seen.add(s.name);
  const tag=!s.hasCapture?' (sin captura)':s.name===suggestedName?' ★':'';
  opts.push({value:s.name,label:s.name+tag});
 }
 if(currentVal&&!seen.has(currentVal)){
  opts.push({value:currentVal,label:currentVal+' (no encontrada)'});
 }
 selectEl.textContent='';
 for(const item of opts){
  const opt=document.createElement('option');
  opt.value=item.value;
  opt.textContent=item.label;
  selectEl.append(opt);
 }
 selectEl.value=currentVal;
}

function renderIracingIni(ini,locked){
 const card=el('iracing-ini-card');
 const statusEl=el('iracing-ini-status');
 const detailEl=el('iracing-ini-detail');
 const fixBtn=el('fix-iracing-ini');
 const badge=el('iracing-ini-badge');
 if(!ini||!ini.exists){
  card.dataset.tone='gray';
  statusEl.textContent='app.ini no detectado aún';
  detailEl.textContent='Abre iRacing una vez para crear Documents\\iRacing\\app.ini.';
  fixBtn.hidden=true;
  badge.hidden=true;
  return;
 }
 if(ini.ready){
  card.dataset.tone='green';
  statusEl.textContent='irsdkAutoLogDisk=1 activo';
  detailEl.textContent='Telemetría .ibt automática: GPS, gomas y slip 60 Hz.';
  fixBtn.hidden=true;
  badge.hidden=false;
  return;
 }
 card.dataset.tone='yellow';
 statusEl.textContent='irsdkAutoLogDisk=0 (desactivado)';
 detailEl.textContent='Actívalo en 1 clic para GPS, temperaturas de gomas y slip.';
 fixBtn.hidden=false;
 fixBtn.disabled=locked;
 badge.hidden=true;
}

function renderObsAudit(c,only,locked){
 const connected=!!state.obs.connected;
 const setup=state.obs.setup||null;
 const guide=el('obs-guide-offline');
 const audit=el('obs-audit');
 guide.hidden=only||connected;
 audit.hidden=only||!connected||!setup;
 if(audit.hidden)return;

 const simSource=c.simSource||'auto';
 const bound={iracing:c.obsSceneIracing||'',fh6:c.obsSceneFh6||''};
 const summary=VertexConnectModel.obsSetupSummary(setup,simSource,bound);
 if(!summary)return;

 const outRow=el('obs-output-row');
 outRow.dataset.tone=summary.outputTone;
 el('obs-output-label').textContent=summary.outputLabel;
 el('obs-output-detail').textContent=summary.outputDetail;
 const fixOutBtn=el('fix-obs-output');
 fixOutBtn.hidden=!summary.canQuickFixOutput;
 fixOutBtn.disabled=locked||!!state.obs.externalRecording;
 el('refresh-obs-setup').disabled=locked;

 const sceneBox=el('obs-scene-box');
 sceneBox.dataset.tone=summary.sceneTone;
 el('obs-scene-badge').textContent=summary.sceneBadge;
 el('obs-scene-badge').title=summary.sceneDetail;

 const showIr=simSource==='auto'||simSource==='iracing';
 const showFh=simSource==='auto'||simSource==='fh6';
 el('obs-scene-iracing-wrap').hidden=!showIr;
 el('obs-scene-fh6-wrap').hidden=!showFh;
 el('obs-scene-bindings').classList.toggle('single',!(showIr&&showFh));

 const createBtn=el('create-obs-scene');
 createBtn.textContent=simSource==='iracing'?'+ Escena iRacing':simSource==='fh6'?'+ Escena Forza':'+ Crear escenas';
 createBtn.disabled=locked||!!state.obs.externalRecording;

 const scenes=Array.isArray(setup.scenes)?setup.scenes:[];
 const sig=JSON.stringify([scenes.map(s=>[s.name,s.hasCapture]),bound,setup.suggestedScenes]);
 if(sig!==lastSceneSig){
  lastSceneSig=sig;
  populateSceneSelect(el('obs-scene-iracing'),scenes,bound.iracing,setup.suggestedScenes?.iracing);
  populateSceneSelect(el('obs-scene-fh6'),scenes,bound.fh6,setup.suggestedScenes?.fh6);
 }
 el('obs-scene-iracing').disabled=locked||!!state.obs.externalRecording;
 el('obs-scene-fh6').disabled=locked||!!state.obs.externalRecording;
}

function render(){
 if(!state?.connect)return;
 const c=state.connect;
 const simSource=c.simSource||'auto';
 const signal=VertexConnectModel.simSignal(state,quickMode);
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
 const obs=VertexConnectModel.obsState(!!state.obs.connected,only,externalObs);
 el('obs-signal').dataset.tone=obs.tone;
 el('obs-signal-label').textContent=obs.text;
 for(const input of el('obs-fields').querySelectorAll('input,button'))input.disabled=locked||only;
 for(const id of ['udp-port','apply-port','telemetry-only','data-path','browse-folder','save-folder','auto-record'])el(id).disabled=locked;
 el('obs-state').textContent=only?'Solo telemetría · sin video':externalObs?(state.obs.externalPaused?'OBS tiene una grabación pausada. Detenla en OBS para grabar sesiones automáticamente.':'OBS ya está grabando por tu cuenta. Detenla en OBS para grabar sesiones automáticamente.'):obsVerified&&state.obs.connected?'OBS conectado · listo para grabar':'OBS pendiente de conexión';
 el('obs-next').disabled=locked||(!only&&!(obsVerified&&state.obs.connected));
 renderObsAudit(c,only,locked);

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

 const simName=simSource==='iracing'?'iRacing':simSource==='fh6'?'Forza Horizon 6':'iRacing + Forza 6';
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
  if(obsBusyMsg)error(obsBusyMsg);
  else if(el('connection-error').textContent.startsWith('OBS '))error('');
 }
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
   obsVerified=state.obs.connected;
   quickMode=state.connect.complete;
   step=quickMode?3:1;
  }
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
 lastSceneSig='';
 if(quickMode)await request('connect/complete',{telemetryOnly:false,auto:el('auto-record').checked});
});
el('refresh-obs-setup').onclick=action(async()=>{
 lastSceneSig='';
 await request('connect/obs-check',{});
});
el('fix-obs-output').onclick=action(async()=>{
 lastSceneSig='';
 await request('connect/obs-fix-output',{});
});
el('create-obs-scene').onclick=action(async()=>{
 const simSource=state?.connect?.simSource||'auto';
 lastSceneSig='';
 await request('connect/obs-scene',{action:'create',sim:simSource});
});
el('obs-scene-iracing').onchange=action(async()=>{
 const val=el('obs-scene-iracing').value;
 lastSceneSig='';
 await request('connect/obs-scene',{action:'bind',obsSceneIracing:val,activate:val||undefined});
});
el('obs-scene-fh6').onchange=action(async()=>{
 const val=el('obs-scene-fh6').value;
 lastSceneSig='';
 await request('connect/obs-scene',{action:'bind',obsSceneFh6:val,activate:val||undefined});
});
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
 lastSceneSig='';
 await refresh();
 if(quickMode&&state?.connect.complete){
  el('udp-port').value=state.connect.udpPort;
  el('obs-port').value=state.connect.obsPort;
  el('data-path').value=state.connect.dataPath;
  el('auto-record').checked=state.connect.auto;
  el('telemetry-only').checked=state.connect.telemetryOnly;
  obsVerified=state.obs.connected;
  render();
 }
});
// Keep the common controls inside the hidden final step until status arrives.
el('ready-storage').append(el('storage-settings'));
el('ready-actions').append(el('capture-options'));
refresh();
setInterval(refresh,800);
