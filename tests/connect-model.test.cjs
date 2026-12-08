const test=require('node:test'),assert=require('node:assert/strict');
const {readiness,obsState,forzaOnline,iracingOnline,simOnline,simLabelFor,simSignal,obsSetupSummary,obsChecklistState,canContinueObs}=require('../public/connect-model.js');
test('every Forza, OBS and telemetry-only combination has the requested readiness label',()=>{
 for(const [f,o,t,tone,text] of [
  [true,true,false,'green','LISTO PARA CAPTURAR'],[true,false,true,'green','LISTO PARA CAPTURAR · SIN VIDEO'],[true,true,true,'green','LISTO PARA CAPTURAR · SIN VIDEO'],
  [false,true,false,'yellow','Esperando a Forza'],[false,false,true,'yellow','Esperando a Forza'],[false,true,true,'yellow','Esperando a Forza'],
  [true,false,false,'yellow','Esperando a OBS'],[false,false,false,'gray','Desconectado']
 ])assert.deepEqual(readiness(f,o,t),{tone,text});
});
test('OBS signal gives priority to the explicit telemetry-only selection',()=>{
 assert.deepEqual(obsState(true,false),{tone:'green',text:'OBS conectado'});
 assert.deepEqual(obsState(true,false,true),{tone:'yellow',text:'OBS grabando por tu cuenta'});
 assert.deepEqual(obsState(false,false),{tone:'gray',text:'OBS desconectado'});
 for(const connected of [true,false])assert.deepEqual(obsState(connected,true),{tone:'yellow',text:'Solo telemetría'});
 assert.deepEqual(readiness(true,true,false,true),{tone:'yellow',text:'OBS ocupado · detén tu grabación'});
 assert.deepEqual(readiness(true,true,true,true),{tone:'green',text:'LISTO PARA CAPTURAR · SIN VIDEO'});
});
test('configured Forza status tolerates paused UDP but the first setup still requires fresh packets',()=>{
 const state={packet:{active:false},packetAge:40,gameRunning:true,connect:{forzaConnected:false}};
 assert.equal(forzaOnline(state,true),true);assert.equal(forzaOnline(state,false),false);
 assert.equal(forzaOnline({...state,gameRunning:false},true),false);
 assert.equal(forzaOnline({...state,udpError:'busy'},true),false);
 assert.equal(forzaOnline(null,true),false);
});
test('multi-sim online detection and labels handle iRacing, Forza, and auto modes',()=>{
 assert.equal(simLabelFor('iracing'),'iRacing');
 assert.equal(simLabelFor('fh6'),'Forza');
 assert.equal(simLabelFor('auto'),'tu simulador');
 assert.deepEqual(readiness(false,true,false,false,simLabelFor('iracing')),{tone:'yellow',text:'Esperando a iRacing'});
 const irState={iracingConnected:true,connect:{simSource:'iracing',iracingConnected:true,forzaConnected:false}};
 assert.equal(iracingOnline(irState),true);
 assert.equal(simOnline(irState,false),true);
 assert.equal(simSignal(irState,false).label,'iRacing conectado');
 const autoWait={connect:{simSource:'auto',iracingConnected:false,forzaConnected:false}};
 assert.equal(simOnline(autoWait,false),false);
 assert.equal(simSignal(autoWait,false).label,'Esperando a tu simulador');
});
test('OBS setup summary classifies healthy setup, MKV/pause errors, and unbound empty scenes',()=>{
 const okSetup={
  video:{width:1920,height:1080,fps:60},
  canQuickFixOutput:false,
  scenes:[{name:'iRacing',hasCapture:true},{name:'Forza',hasCapture:true}],
  suggestedScenes:{iracing:'iRacing',fh6:'Forza'},
  checks:[
   {id:'format',status:'ok',label:'Hybrid MP4 (.mp4)',detail:''},
   {id:'encoder',status:'ok',label:'NVENC H.264',detail:''},
   {id:'scene',status:'ok',label:'Escena "iRacing"',detail:''},
  ],
 };
 const ok=obsSetupSummary(okSetup,'auto',{iracing:'iRacing',fh6:'Forza'});
 assert.equal(ok.outputTone,'green');
 assert.equal(ok.sceneTone,'green');
 assert.equal(ok.sceneBadge,'✓ Escena vinculada');
 assert.match(ok.outputLabel,/1080p60/);

 const badSetup={
  video:{},
  canQuickFixOutput:true,
  scenes:[{name:'Escena',hasCapture:false}],
  suggestedScenes:{iracing:null,fh6:null},
  checks:[
   {id:'format',status:'error',label:'Formato MKV (.mkv)',detail:'Usa Hybrid MP4'},
   {id:'encoder',status:'error',label:'Sin pausas',detail:'Cambia calidad'},
   {id:'scene',status:'error',label:'Escena "Escena" sin captura',detail:'Sin captura'},
  ],
 };
 const bad=obsSetupSummary(badSetup,'iracing',{});
 assert.equal(bad.outputTone,'red');
 assert.equal(bad.canQuickFixOutput,true);
 assert.equal(bad.sceneTone,'red');
 assert.deepEqual(bad.missingSims,['iracing']);
});
test('OBS Step 2 blocks continuation until all manual checklist items are ticked (unless telemetry-only)',()=>{
 assert.deepEqual(obsChecklistState({scene:true,format:true,encoder:false,video:false}),{done:2,total:4,complete:false});
 assert.deepEqual(obsChecklistState({scene:true,format:true,encoder:true,video:true}),{done:4,total:4,complete:true});
 assert.equal(canContinueObs(true,true,false,false),false);
 assert.equal(canContinueObs(false,false,false,true),false);
 assert.equal(canContinueObs(true,true,false,true),true);
 assert.equal(canContinueObs(false,false,true,false),true);
});
