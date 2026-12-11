const test=require('node:test'),assert=require('node:assert/strict');
const {page,windowRange,availability,actions}=require('../public/home-model.js');
test('library pages are deterministic, bounded and retain actual storage state',()=>{
 const items=Array.from({length:105},(_,i)=>({id:String(i),created:i,availability:{local:true,cloud:false}}));
 const first=page(items,0,12),second=page(items,first.nextOffset,12);
 assert.equal(first.total,105);assert.equal(first.items.length,12);assert.equal(first.items[0].id,'104');
 assert.equal(second.items[0].id,'92');assert.equal(new Set([...first.items,...second.items].map(i=>i.id)).size,24);
 assert.equal(page(items,96,12).nextOffset,null);assert.equal(page(items,1000,12).items.length,0);
 assert.equal(page(items,0,100000).items.length,48);assert.equal(items[0].id,'0');
});
test('ten thousand sessions keep only a viewport and overscan in the DOM',()=>{
 for(const scroll of [0,1120,560000,1119000]){
  const range=windowRange(10000,scroll,800);
  assert.ok(range.end-range.start<=15);assert.ok(range.start>=0);assert.ok(range.end<=10000);
  assert.equal(range.top+(range.end-range.start)*112+range.bottom,1120000);
 }
 assert.deepEqual(windowRange(0,0,800),{start:0,end:0,top:0,bottom:0});
});
test('local, synchronized and cloud-only badges represent separate availability',()=>{
 assert.deepEqual(availability({}),{local:true,cloud:false,temporary:false});
 assert.deepEqual(availability({availability:{local:true,cloud:true}}),{local:true,cloud:true,temporary:false});
 assert.deepEqual(availability({availability:{local:false,cloud:true}}),{local:false,cloud:true,temporary:false});
});
test('cloud actions are scaffolding and never enable unsupported cloud deletion',()=>{
 const local=actions({id:'a'},null);assert.equal(local.find(a=>a.key==='delete-local').enabled,true);assert.equal(local.find(a=>a.key==='sync').enabled,false);
 assert.equal(actions({id:'a'},'a').find(a=>a.key==='delete-all').enabled,false);
 const cloud=actions({id:'a',featured:true,availability:{local:false,cloud:true}},null);
 assert.equal(cloud[0].label,'Quitar favorito');assert.ok(!cloud.some(a=>a.key==='delete-local'));
 assert.equal(cloud.find(a=>a.key==='download').enabled,false);assert.equal(cloud.find(a=>a.key==='delete-all').enabled,false);
});

test('library scrolling settles on a whole row at the top, except at the strict bottom bound',()=>{
 const {snapTop}=require('../public/home-model.js');
 assert.equal(snapTop(151,1000),112);assert.equal(snapTop(180,1000),224);
 assert.equal(snapTop(1000,1000),1000);assert.equal(snapTop(-1,1000),0);assert.equal(snapTop(50,50),50);
 for(let i=0;i<2000;i+=17)assert.equal(i>=1866?snapTop(i,1867):snapTop(i,1867)%112,i>=1866?1867:0);
});

test('FH6 classes include R and the shifted X, with compatible 999-point senders',()=>{
 const {classLabel}=require('../public/home-model.js');
 assert.equal(classLabel(5,900),'S2');assert.equal(classLabel(6,901),'R');assert.equal(classLabel(6,998),'R');assert.equal(classLabel(7,999),'X');assert.equal(classLabel(6,999),'X');
 assert.equal(classLabel(3,613),'A');assert.equal(classLabel(99,800),null);assert.equal(classLabel(null,800),null);
});

test('iRacing sessions present structured car title, circuit+layout, sim-native session type, and brand resolution',()=>{
 const {sessionPresentation,sessionTypeLabel,resolveBrandByName,brandKey}=require('../public/home-model.js');
 assert.equal(sessionTypeLabel('Offline Testing'),'Test');
 assert.equal(sessionTypeLabel('Practice'),'Practice');
 assert.equal(sessionTypeLabel('Open Qualify'),'Qualify');
 assert.equal(sessionTypeLabel('Race'),'Race');
 assert.equal(sessionTypeLabel('Warm Up'),'Warmup');
 assert.equal(sessionTypeLabel('Time Trial'),'Time Trial');

 const auto=sessionPresentation({
  sim:'iracing',
  name:'Offline Testing · Charlotte Motor Speedway · BMW M2 Racing (G87)',
  carName:'BMW M2 Racing (G87)',
  trackName:'Charlotte Motor Speedway',
  trackConfig:'2025 Roval',
  sessionType:'Offline Testing'
 });
 assert.equal(auto.structured,true);
 assert.equal(auto.eyebrow,'ANÁLISIS · IRACING');
 assert.equal(auto.headerTitle,'BMW M2 Racing (G87)');
 assert.equal(auto.headerCarNote,null);
 assert.equal(auto.listTitle,'BMW M2 Racing (G87)');
 assert.equal(auto.track,'Charlotte Motor Speedway');
 assert.equal(auto.trackConfig,'2025 Roval');

 const custom=sessionPresentation({
  sim:'iracing',
  name:'Setup lluvia viernes',
  carName:'Toyota GR86',
  trackName:'Virginia International Raceway',
  trackConfig:'Grand Course',
  sessionType:'Practice'
 });
 assert.equal(custom.headerTitle,'Setup lluvia viernes');
 assert.equal(custom.headerCarNote,'Toyota GR86');
 assert.equal(custom.listTitle,'Toyota GR86');
 assert.equal(custom.eyebrow,'ANÁLISIS · IRACING');

 const fh6=sessionPresentation({sim:'fh6',name:'Carrera nocturna',carName:'2022 Toyota GR86'});
 assert.equal(fh6.structured,false);
 assert.equal(fh6.eyebrow,'ANÁLISIS DE SESIÓN');
 assert.equal(fh6.headerTitle,'Carrera nocturna');
 assert.equal(fh6.listTitle,'2022 Toyota GR86');
 assert.equal(fh6.listSubtitle,'Carrera nocturna');

 const brands=require('../car-brands.json');
 assert.equal(resolveBrandByName('BMW M2 Racing (G87)',brands)?.logo,'brand-bmw-m.png');
 assert.equal(resolveBrandByName('Toyota GR86',brands)?.logo,'emblem-toyota.svg');
 assert.equal(resolveBrandByName('Porsche 911 GT3 R (992)',brands)?.logo,'emblem-porsche.svg');
 assert.equal(resolveBrandByName('Mercedes-AMG GT3 2020',brands)?.logo,'brand-mercedes-amg.png');
 assert.equal(resolveBrandByName('Dallara F3',brands),null);
 assert.notEqual(brandKey({carOrdinal:0,carName:'BMW M2 Racing (G87)'}),brandKey({carOrdinal:0,carName:'Toyota GR86'}));
});

test('library paging reports availableSims and filters by simulator only when requested',()=>{
 const {page}=require('../public/home-model.js');
 const iracingOnly=[
  {id:'a',sim:'iracing',created:10},
  {id:'b',sim:'iracing',created:20},
 ];
 const p1=page(iracingOnly,0,12);
 assert.deepEqual(p1.availableSims,['iracing']);
 assert.deepEqual(p1.simCounts,{iracing:2});
 assert.equal(p1.total,2);

 const mixed=[
  {id:'a',sim:'iracing',created:10},
  {id:'b',created:20},
  {id:'c',sim:'iracing',created:30},
  {id:'d',sim:'fh6',created:40},
 ];
 const all=page(mixed,0,12);
 assert.deepEqual(all.availableSims,['iracing','fh6']);
 assert.deepEqual(all.simCounts,{iracing:2,fh6:2});
 assert.equal(all.total,4);

 const onlyIr=page(mixed,0,12,'iracing');
 assert.equal(onlyIr.total,2);
 assert.deepEqual(onlyIr.items.map(i=>i.id),['c','a']);
 assert.deepEqual(onlyIr.availableSims,['iracing','fh6']);

 const onlyFh=page(mixed,0,12,'fh6');
 assert.equal(onlyFh.total,2);
 assert.deepEqual(onlyFh.items.map(i=>i.id),['d','b']);
});

test('groupLibrarySessions groups reservation stints and attaches pre-race Practice to Qualy+Race event',()=>{
 const {groupLibrarySessions}=require('../public/home-model.js');
 const stints=[
  // Sebastián race session: Practice had different SubSessionId (practice server) 90s before Lone Qualify + Race
  {
   id:'p1',sim:'iracing',sessionType:'Practice',carName:'Mazda MX-5 Cup',carId:67,
   trackName:'Charlotte Motor Speedway',trackConfig:'2025 Roval',trackId:554,
   iracingSubSessionId:90689725,reservationId:'res-seb',simulatorName:'Simulador 2',visitDurationMinutes:30,
   visitStartsAt:'2026-12-10T02:23:21Z',created:1000,ended:1389,duration:389,lapCount:4,stintNumber:1
  },
  {
   id:'q1',sim:'iracing',sessionType:'Lone Qualify',carName:'Mazda MX-5 Cup',carId:67,
   trackName:'Charlotte Motor Speedway',trackConfig:'2025 Roval',trackId:554,
   iracingSubSessionId:90689923,reservationId:'res-seb',simulatorName:'Simulador 2',visitDurationMinutes:30,
   visitStartsAt:'2026-12-10T02:23:21Z',created:1500,ended:1845,duration:345,lapCount:4,stintNumber:2
  },
  {
   id:'r1',sim:'iracing',sessionType:'Race',carName:'Mazda MX-5 Cup',carId:67,
   trackName:'Charlotte Motor Speedway',trackConfig:'2025 Roval',trackId:554,
   iracingSubSessionId:90689923,reservationId:'res-seb',simulatorName:'Simulador 2',visitDurationMinutes:30,
   visitStartsAt:'2026-12-10T02:23:21Z',created:1855,ended:2624,duration:769,lapCount:7,stintNumber:3
  },
  // Earlier testing session (stays a normal stint inside its session group)
  {
   id:'t1',sim:'iracing',sessionType:'Offline Testing',carName:'Ligier JS P320',carId:165,
   trackName:'Circuit de Spa-Francorchamps',trackConfig:'Grand Prix',trackId:523,
   iracingSubSessionId:111111,reservationId:'res-luis',simulatorName:'Simulador 1',visitDurationMinutes:30,
   visitStartsAt:'2026-12-10T01:22:30Z',created:500,ended:922,duration:422,lapCount:3,stintNumber:1
  }
 ];

 const groups=groupLibrarySessions(stints);
 assert.equal(groups.length,2);
 assert.equal(groups[0].reservationId,'res-seb');
 assert.equal(groups[0].hasRaceEvent,true);
 assert.equal(groups[0].entries.length,1);
 assert.equal(groups[0].entries[0].kind,'race_event');
 assert.deepEqual(groups[0].entries[0].phases.map(p=>p.phase),['practice','qualify','race']);
 assert.deepEqual(groups[0].entries[0].phases.map(p=>p.item.id),['p1','q1','r1']);

 assert.equal(groups[1].reservationId,'res-luis');
 assert.equal(groups[1].hasRaceEvent,false);
 assert.equal(groups[1].entries[0].kind,'stint');
});
